/**
 * The builder's create/save action, shared by the Design step's own button and
 * the stepper footer's last-step button so both do exactly the same thing.
 */
import { useCallback, useMemo } from 'react';
import { notifications } from '@mantine/notifications';
import { upsertComponent, appUrl } from 'depictio-react-core';
import { useBuilderStore } from '../store/useBuilderStore';
import { buildMetadata } from '../buildMetadata';

export function useSaveComponent(): {
  /** The component can be saved (type, dashboard and data binding are set). */
  ready: boolean;
  /** Saves; resolves true once persisted (the page is then redirected). */
  save: () => Promise<boolean>;
} {
  const state = useBuilderStore();

  const ready = useMemo(() => {
    if (!state.componentType) return false;
    if (!state.dashboardId || !state.componentId) return false;
    if (state.mode === 'create') {
      // Text and highlight components are stand-alone — no workflow/DC
      // binding required (a highlight's figure has its own, on its tab).
      const unbound = state.componentType === 'text' || state.componentType === 'highlight';
      if (!unbound && (!state.wfId || !state.dcId)) return false;
    }
    return true;
  }, [state]);

  const save = useCallback(async (): Promise<boolean> => {
    if (!ready || state.saving) return false;
    state.setSaving(true);
    state.setSaveError(null);
    try {
      const metadata = buildMetadata(state);
      await upsertComponent(state.dashboardId!, metadata, {
        // A genome browser needs the full grid width to read as one;
        // `defaultLayoutForType` has no jbrowse case and would give it a
        // half-width box.
        appendLayout:
          state.mode === 'create' &&
          (state.componentType === 'jbrowse' ? { panel: 'right', w: 8, h: 6 } : true),
      });
      notifications.show({
        color: 'teal',
        title: state.mode === 'create' ? 'Component created' : 'Component updated',
        message: '',
        autoClose: 1500,
      });
      const dashboardId = state.dashboardId;
      window.setTimeout(() => {
        window.location.assign(appUrl(`/dashboard-edit/${dashboardId}`));
      }, 600);
      // `saving` stays true: the page is about to navigate away, and every save
      // button reads it, so a second click cannot create a duplicate.
      return true;
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      state.setSaveError(msg);
      notifications.show({
        color: 'red',
        title: 'Save failed',
        message: msg,
        autoClose: 5000,
      });
      state.setSaving(false);
      return false;
    }
  }, [ready, state]);

  return { ready, save };
}
