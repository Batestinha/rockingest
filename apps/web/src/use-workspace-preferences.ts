import { useSyncExternalStore } from "react";
import { getPreferences, subscribePreferences } from "./workspace-preferences.js";
export function useWorkspacePreferences() {
  return useSyncExternalStore(subscribePreferences, getPreferences, getPreferences);
}
