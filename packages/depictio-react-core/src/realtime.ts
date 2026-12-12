/**
 * Real-time event subscription for the React viewer.
 *
 * Mirrors the disabled-but-built Dash plumbing:
 *   ``depictio/dash/components/realtime_websocket.py`` (frontend)
 *   ``depictio/dash/layouts/realtime_callbacks.py`` (callbacks)
 *   ``depictio/api/v1/endpoints/events_endpoints/routes.py`` (backend)
 *
 * Subscribes to ``/depictio/api/v1/events/ws?dashboard_id=…`` and
 * authenticates with a first message (``{type: 'auth', token: …}``) so the
 * JWT never travels in the URL. Exposes connection state + the most recent
 * ``data_collection_updated``
 * event. The viewer uses this to surface a "Data updated" notification
 * (manual mode) or to silently re-fire ``bulkComputeCards`` (auto mode).
 *
 * Callers control behavior via the ``mode`` opt:
 *   - ``manual`` (default): event fires the hook's ``onUpdate`` callback;
 *     the host decides what to render (typically a notification with a
 *     "Refresh" action).
 *   - ``auto``: still fires ``onUpdate``, but with ``auto: true`` so the host
 *     can re-fetch component data immediately.
 *
 * Pause/resume suppresses ``onUpdate`` while keeping the socket open.
 */

import { useEffect, useRef, useState, useCallback } from 'react';

import { ensureFreshAccessToken, fetchAuthStatus } from './api';
import { appUrl } from './basePath';

let realtimeAvailablePromise: Promise<boolean> | null = null;

/** Whether this server has the realtime WebSocket (DEPICTIO_EVENTS_ENABLED).
 *  Asked once per page: with events off the route does not exist and every
 *  handshake is refused, so the hooks below would retry it every 30 s for as
 *  long as the page stays open. An older backend that does not say, or a
 *  failed probe, reads as "available" — the previous behaviour. */
export function realtimeAvailable(): Promise<boolean> {
  if (!realtimeAvailablePromise) {
    realtimeAvailablePromise = fetchAuthStatus()
      .then((status) => status.events_enabled !== false)
      .catch(() => true);
  }
  return realtimeAvailablePromise;
}

/** Test hook: forget the cached answer. */
export function resetRealtimeAvailableForTests(): void {
  realtimeAvailablePromise = null;
}

export type RealtimeStatus = 'connecting' | 'connected' | 'disconnected';

export type RealtimeMode = 'manual' | 'auto';

/** Discriminated union of message shapes sent by the backend
 *  ``handle_client_message`` + ``EventService``. We only care about a handful
 *  for the viewer; everything else is logged and ignored. */
export type RealtimeEvent =
  | {
      event_type: 'connection_established';
      client_id?: string;
      timestamp?: string;
    }
  | {
      event_type: 'data_collection_updated' | 'data_collection_created';
      timestamp: string;
      dashboard_id?: string;
      data_collection_id?: string;
      payload?: Record<string, unknown>;
    }
  | {
      event_type: 'task_event' | 'ingestion_event';
      timestamp?: string;
      dashboard_id?: string;
      payload?: Record<string, unknown>;
    }
  | {
      /** An inbound migration request appeared or changed status (admins only). */
      event_type: 'migration_event';
      timestamp?: string;
      dashboard_id?: string;
      payload?: {
        request_id?: string;
        status?: string;
        project_name?: string | null;
        source?: string | null;
      };
    }
  | { event_type: 'heartbeat'; timestamp?: string }
  | { type: 'subscribed' | 'unsubscribed' | 'pong'; dashboard_id?: string };

/** Pseudo dashboard id the backend uses as the admin monitoring pub/sub
 *  channel. Must match ``ADMIN_MONITORING_CHANNEL`` in the Python models. */
export const ADMIN_MONITORING_CHANNEL = '__admin_monitoring__';

interface UseDataCollectionUpdatesOptions {
  /** Whether the host wants to receive update events. Defaults to true. */
  enabled?: boolean;
  /** ``manual`` (default) just notifies; ``auto`` flags events for silent
   *  re-fetch. The hook returns the chosen mode so a single state-of-record
   *  drives both the toggle UI and the consumer's reaction. */
  mode?: RealtimeMode;
  /** Pause / resume — suppresses ``onUpdate`` callbacks while keeping the
   *  socket open so reconnects don't pile up after a long pause. */
  paused?: boolean;
  /** Fired on every ``data_collection_updated`` event (when not paused).
   *  ``auto: true`` means the host should refresh silently; ``auto: false``
   *  means it should surface a notification and let the user choose. */
  onUpdate?: (
    event: Extract<
      RealtimeEvent,
      { event_type: 'data_collection_updated' | 'data_collection_created' }
    >,
    auto: boolean,
  ) => void;
}

interface UseDataCollectionUpdatesResult {
  status: RealtimeStatus;
  /** Set when an event arrives but the host is paused — lets the indicator
   *  show a "pending update" badge until the user reconnects / unpauses. */
  pendingUpdate: boolean;
  /** Manual override: dismiss the pending-update badge (e.g. after the host
   *  has applied the update by re-running its bulk fetches). */
  acknowledgePending: () => void;
}

/** Build the ``ws[s]://…/depictio/api/v1/events/ws`` URL from the current
 *  page's location. Mirrors the port-resolution dance in
 *  ``depictio/dash/layouts/realtime_callbacks.py:register_websocket_url_callback``
 *  (HTTPS → wss; dev's Dash port 5080 maps to API port 8058). No credential
 *  goes in the URL — auth travels as the first WebSocket message. */
function buildWebSocketUrl(dashboardId: string): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const hostname = window.location.hostname;
  let port: string | null = window.location.port || null;

  // Dev convenience: Dash on 5080 → API on 8058. The React viewer normally
  // runs on 8122 same-origin so this branch rarely fires there, but keeps
  // parity with the Dash callback for shared environments.
  if (port === '5080') port = '8058';
  // Standard https / http on default port: keep empty so URL is clean.
  if (window.location.protocol === 'https:' && (port === '443' || port === '')) port = null;
  if (window.location.protocol === 'http:' && (port === '80' || port === '')) port = null;

  const portSuffix = port ? `:${port}` : '';
  return `${proto}//${hostname}${portSuffix}${appUrl('/depictio/api/v1/events/ws')}?dashboard_id=${encodeURIComponent(dashboardId)}`;
}

// A WebSocket cannot ride `authFetch`, so these two connect paths resolve the
// token through `ensureFreshAccessToken` and send it as the first message.
// That matters most here: a dashboard left open past the access token's 1 h
// life reconnects on its own, and would otherwise reconnect with a token the
// backend has already stopped accepting.

/** Subscribe to dashboard-scoped backend events. The hook owns one WebSocket
 *  for the current dashboard, reconnects with capped exponential backoff,
 *  and dispatches ``data_collection_updated`` events to ``onUpdate``. */
export function useDataCollectionUpdates(
  dashboardId: string | null,
  opts: UseDataCollectionUpdatesOptions = {},
): UseDataCollectionUpdatesResult {
  const { enabled = true, mode = 'manual', paused = false, onUpdate } = opts;

  const [status, setStatus] = useState<RealtimeStatus>('disconnected');
  const [pendingUpdate, setPendingUpdate] = useState(false);

  // Hold the latest opt callbacks in refs so reconnects don't tear down the
  // socket every time the consumer re-renders with new closures.
  const onUpdateRef = useRef(onUpdate);
  onUpdateRef.current = onUpdate;
  const modeRef = useRef(mode);
  modeRef.current = mode;
  const pausedRef = useRef(paused);
  pausedRef.current = paused;

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectAttempts = useRef(0);

  const acknowledgePending = useCallback(() => setPendingUpdate(false), []);

  useEffect(() => {
    if (!enabled || !dashboardId) {
      setStatus('disconnected');
      return undefined;
    }

    let disposed = false;

    const connect = async () => {
      if (disposed) return;
      if (!(await realtimeAvailable())) {
        if (!disposed) setStatus('disconnected');
        return;
      }
      if (disposed) return;
      const token = await ensureFreshAccessToken();
      // Re-check: the effect can be torn down while the refresh is in flight.
      if (disposed) return;
      const url = buildWebSocketUrl(dashboardId);
      setStatus('connecting');

      let ws: WebSocket;
      try {
        ws = new WebSocket(url);
      } catch (err) {
        // Most browsers fail synchronously for malformed URLs only — log and
        // schedule a reconnect so the host doesn't see a permanent broken state.
        console.warn('[realtime] WebSocket constructor failed:', err);
        scheduleReconnect();
        return;
      }
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposed) return;
        reconnectAttempts.current = 0;
        setStatus('connected');
        try {
          // First-message auth: keeps the JWT out of the URL (proxy access
          // logs, browser history). Anonymous mode just ignores it server-side.
          ws.send(JSON.stringify({ type: 'auth', token }));
          // Belt-and-braces: the URL already carries dashboard_id, but the
          // backend also accepts an explicit subscribe message. Keeps state
          // consistent if the connection_manager API ever changes.
          ws.send(JSON.stringify({ type: 'subscribe', dashboard_id: dashboardId }));
        } catch {
          // ignore
        }
      };

      ws.onmessage = (ev) => {
        if (disposed) return;
        let parsed: RealtimeEvent;
        try {
          parsed = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (
          'event_type' in parsed &&
          (parsed.event_type === 'data_collection_updated' ||
            parsed.event_type === 'data_collection_created')
        ) {
          if (pausedRef.current) {
            setPendingUpdate(true);
            return;
          }
          onUpdateRef.current?.(parsed, modeRef.current === 'auto');
        }
      };

      ws.onerror = () => {
        if (disposed) return;
        // Most onerror events are followed by onclose; let the close handler
        // schedule the reconnect to avoid double timers.
      };

      ws.onclose = () => {
        if (disposed) return;
        setStatus('disconnected');
        scheduleReconnect();
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      const attempt = reconnectAttempts.current++;
      // 1s, 2s, 4s, 8s, capped at 30s. Resets on successful onopen.
      const delay = Math.min(30_000, 1_000 * 2 ** Math.min(attempt, 5));
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
      reconnectTimer.current = setTimeout(connect, delay);
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current);
        reconnectTimer.current = null;
      }
      if (wsRef.current) {
        try {
          wsRef.current.close();
        } catch {
          // ignore
        }
        wsRef.current = null;
      }
      setStatus('disconnected');
    };
    // The connection identity is (dashboardId, enabled). Mode/paused/onUpdate
    // changes are picked up via refs without tearing down the socket.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, enabled]);

  // Whenever the host pauses, surface any pending update so the indicator
  // stays accurate. Whenever it unpauses, clear pendingUpdate (the host is
  // responsible for triggering its refetch).
  useEffect(() => {
    if (!paused) setPendingUpdate(false);
  }, [paused]);

  return { status, pendingUpdate, acknowledgePending };
}

export type MonitoringLiveEvent = Extract<
  RealtimeEvent,
  { event_type: 'task_event' | 'ingestion_event' }
>;

export type MigrationLiveEvent = Extract<RealtimeEvent, { event_type: 'migration_event' }>;

interface UseMonitoringEventsOptions {
  /** Subscribe only when true (e.g. the panel is mounted/visible). */
  enabled?: boolean;
  /** Fired on each task_event / ingestion_event push. */
  onEvent?: (event: MonitoringLiveEvent) => void;
  /** Fired when an inbound migration request appears or changes status. */
  onMigrationEvent?: (event: MigrationLiveEvent) => void;
}

/**
 * Subscribe to the admin monitoring channel for live task/ingestion status
 * pushes. Mirrors {@link useDataCollectionUpdates} (same socket URL builder,
 * first-message auth, capped-backoff reconnect) but targets the
 * ``__admin_monitoring__`` pseudo-dashboard the backend gates on ``is_admin``.
 *
 * If real-time events are disabled server-side the socket simply never delivers
 * (or closes immediately) and the panel keeps working off its polling baseline.
 */
export function useMonitoringEvents(
  opts: UseMonitoringEventsOptions = {},
): { status: RealtimeStatus } {
  const { enabled = true, onEvent, onMigrationEvent } = opts;

  const [status, setStatus] = useState<RealtimeStatus>('disconnected');
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const onMigrationEventRef = useRef(onMigrationEvent);
  onMigrationEventRef.current = onMigrationEvent;

  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reconnectAttempts = useRef(0);

  useEffect(() => {
    if (!enabled) {
      setStatus('disconnected');
      return undefined;
    }

    let disposed = false;

    const connect = async () => {
      if (disposed) return;
      if (!(await realtimeAvailable())) {
        if (!disposed) setStatus('disconnected');
        return;
      }
      if (disposed) return;
      const token = await ensureFreshAccessToken();
      // Re-check: the effect can be torn down while the refresh is in flight.
      if (disposed) return;
      const url = buildWebSocketUrl(ADMIN_MONITORING_CHANNEL);
      setStatus('connecting');

      let ws: WebSocket;
      try {
        ws = new WebSocket(url);
      } catch (err) {
        console.warn('[monitoring] WebSocket constructor failed:', err);
        scheduleReconnect();
        return;
      }
      wsRef.current = ws;

      ws.onopen = () => {
        if (disposed) return;
        reconnectAttempts.current = 0;
        setStatus('connected');
        try {
          // First-message auth: keeps the JWT out of the URL. See
          // useDataCollectionUpdates for the anonymous-mode note.
          ws.send(JSON.stringify({ type: 'auth', token }));
          ws.send(JSON.stringify({ type: 'subscribe', dashboard_id: ADMIN_MONITORING_CHANNEL }));
        } catch {
          // ignore
        }
      };

      ws.onmessage = (ev) => {
        if (disposed) return;
        let parsed: RealtimeEvent;
        try {
          parsed = JSON.parse(ev.data);
        } catch {
          return;
        }
        if (
          'event_type' in parsed &&
          (parsed.event_type === 'task_event' || parsed.event_type === 'ingestion_event')
        ) {
          onEventRef.current?.(parsed);
        } else if ('event_type' in parsed && parsed.event_type === 'migration_event') {
          onMigrationEventRef.current?.(parsed);
        }
      };

      ws.onclose = () => {
        if (disposed) return;
        setStatus('disconnected');
        scheduleReconnect();
      };
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      const attempt = reconnectAttempts.current++;
      const delay = Math.min(30_000, 1_000 * 2 ** Math.min(attempt, 5));
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current);
      reconnectTimer.current = setTimeout(connect, delay);
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current);
        reconnectTimer.current = null;
      }
      if (wsRef.current) {
        try {
          wsRef.current.close();
        } catch {
          // ignore
        }
        wsRef.current = null;
      }
      setStatus('disconnected');
    };
  }, [enabled]);

  return { status };
}
