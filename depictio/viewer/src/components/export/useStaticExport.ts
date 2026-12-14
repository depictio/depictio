import { useCallback, useEffect, useRef, useState } from 'react';
import {
  dispatchStaticExport,
  downloadStaticExport,
  getStaticExportAccess,
  pollStaticExport,
  preflightStaticExport,
  type AnalysisState,
  type StaticExportPreflight,
} from 'depictio-react-core';
import { staticFileName } from './staticExportView';

const POLL_FIRST_MS = 800;
const POLL_INTERVAL_MS = 1500;
/** Matches the backend build task's time_limit (900 s): past that the job can
 *  no longer succeed, so the modal stops polling instead of waiting forever. */
const POLL_TIMEOUT_MS = 15 * 60 * 1000;

/** A dashboard-only build, as the export modal shows it: started, then ready
 *  to download, or failed. */
export interface StaticJob {
  status: 'running' | 'ready' | 'error';
  jobId: string | null;
  /** The built file, in bytes (known once it is ready). */
  size: number | null;
  /** Why it failed. */
  reason: string | null;
  startedAt: number;
}

export interface StaticExportState {
  /** A visitor of a project that offers its copies (#1480): their export is a
   *  public build, which never carries the Python runtime. */
  visitor: boolean;
  /** Whether this reader may build their own file; null while it is asked. */
  canBuild: boolean | null;
  preflight: StaticExportPreflight | null;
  loading: boolean;
  error: string | null;
  /** The optional Python runtime: off unless the reader turns it on, it adds
   *  about 50 MB to the file and about 10 s before the first tab settles. */
  pythonChoice: boolean;
  setPythonChoice: (on: boolean) => void;
  job: StaticJob | null;
  downloading: boolean;
  downloaded: string | null;
  build: () => Promise<void>;
  download: () => Promise<void>;
}

/**
 * The dashboard-only (serverless) export, as one output of the export modal:
 * who may build it, its preflight (what each tile becomes, what the file
 * carries), and the build job (dispatch, poll, download).
 *
 * The preflight is the slow part (it loads each collection and tries to redraw
 * every figure), so it runs only once `wantPreflight` is true, i.e. when the
 * reader picks this output. Closing the modal stops the client-side polling;
 * the server keeps building, and exporting again is cheap (idempotent
 * dispatch).
 */
export function useStaticExport({
  opened,
  dashboardId,
  title,
  viewState,
  wantPreflight,
}: {
  opened: boolean;
  dashboardId: string | null;
  title?: string | null;
  /** The view on screen, read when the modal opened: the bundle's frozen tiles
   *  are computed at its filters and it opens on them. */
  viewState: AnalysisState | null;
  wantPreflight: boolean;
}): StaticExportState {
  const [visitor, setVisitor] = useState(false);
  const [canBuild, setCanBuild] = useState<boolean | null>(null);
  const [preflight, setPreflight] = useState<StaticExportPreflight | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pythonChoice, setPythonChoice] = useState(false);
  const [job, setJob] = useState<StaticJob | null>(null);
  const [downloading, setDownloading] = useState(false);
  const [downloaded, setDownloaded] = useState<string | null>(null);
  // Set on close/unmount so in-flight promises and the poll loop go quiet
  // instead of setting state on a closed modal.
  const cancelledRef = useRef(false);
  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Reset whenever the modal opens, and ask who may build.
  useEffect(() => {
    if (!opened || !dashboardId) return;
    cancelledRef.current = false;
    setPreflight(null);
    setLoading(false);
    setError(null);
    setPythonChoice(false);
    setVisitor(false);
    setCanBuild(null);
    setJob(null);
    setDownloaded(null);
    void getStaticExportAccess(dashboardId).then((access) => {
      if (cancelledRef.current) return;
      setVisitor(access.public);
      setCanBuild(access.allowed);
    });
    return () => {
      cancelledRef.current = true;
      if (pollTimerRef.current) clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    };
  }, [opened, dashboardId]);

  // The preflight is for "My view" by a reader who may build.
  const run = opened && Boolean(dashboardId) && wantPreflight && canBuild === true;
  useEffect(() => {
    if (!run || !dashboardId || preflight) return;
    setLoading(true);
    preflightStaticExport(dashboardId)
      .then((pf) => {
        if (cancelledRef.current) return;
        setPreflight(pf);
        // On when some tile needs it: the reader sees what it adds and can
        // turn it off (#1480).
        setPythonChoice((pf.python_runtime?.candidates.length ?? 0) > 0);
      })
      .catch((err: unknown) => {
        if (!cancelledRef.current) setError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelledRef.current) setLoading(false);
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [run]);

  const build = useCallback(async () => {
    if (!dashboardId) return;
    setError(null);
    setDownloaded(null);
    const startedAt = Date.now();
    setJob({ status: 'running', jobId: null, size: null, reason: null, startedAt });

    const settle = (next: Partial<StaticJob> & { status: StaticJob['status'] }) => {
      if (cancelledRef.current) return;
      setJob((prev) => ({
        jobId: null,
        size: null,
        reason: null,
        startedAt,
        ...prev,
        ...next,
      }));
    };
    const fail = (reason: string) => settle({ status: 'error', reason });

    try {
      const started = await dispatchStaticExport(
        dashboardId,
        pythonChoice ? 'on' : 'off',
        viewState,
      );
      if (cancelledRef.current) return;
      if (started.status === 'failed') {
        fail(started.error || 'Static export failed');
        return;
      }
      if (started.status === 'done') {
        settle({
          status: 'ready',
          jobId: started.job_id,
          size: started.result?.size_bytes ?? null,
        });
        return;
      }
      settle({ status: 'running', jobId: started.job_id });
      const tick = async () => {
        if (cancelledRef.current) return;
        if (Date.now() - startedAt > POLL_TIMEOUT_MS) {
          fail(
            'Static export timed out after 15 minutes. The build may still finish server-side: try again later.',
          );
          return;
        }
        try {
          const status = await pollStaticExport(started.job_id);
          if (cancelledRef.current) return;
          if (status.status === 'done') {
            settle({
              status: 'ready',
              jobId: status.job_id,
              size: status.result?.size_bytes ?? null,
            });
          } else if (status.status === 'failed') {
            fail(status.error || 'Static export failed');
          } else {
            pollTimerRef.current = setTimeout(tick, POLL_INTERVAL_MS);
          }
        } catch (err) {
          fail(err instanceof Error ? err.message : String(err));
        }
      };
      pollTimerRef.current = setTimeout(tick, POLL_FIRST_MS);
    } catch (err) {
      fail(err instanceof Error ? err.message : String(err));
    }
  }, [dashboardId, pythonChoice, viewState]);

  const download = useCallback(async () => {
    if (!dashboardId || !job?.jobId) return;
    setDownloading(true);
    setError(null);
    try {
      const name = staticFileName(title, dashboardId);
      await downloadStaticExport(job.jobId, name);
      if (!cancelledRef.current) setDownloaded(name);
    } catch (err) {
      if (!cancelledRef.current) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!cancelledRef.current) setDownloading(false);
    }
  }, [dashboardId, job, title]);

  return {
    visitor,
    canBuild,
    preflight,
    loading,
    error,
    pythonChoice,
    setPythonChoice,
    job,
    downloading,
    downloaded,
    build,
    download,
  };
}
