import { Space, Switch, Tag, Typography } from "antd";
import type { JSX } from "react";
import { useCallback, useEffect, useRef, useState } from "react";

const { Text } = Typography;

interface UseAutoRefreshOptions {
  enabled: boolean;
  intervalMs: number;
  onRefresh: () => Promise<void>;
  paused?: boolean;
}

export function useAutoRefresh(options: UseAutoRefreshOptions): { autoRefreshInFlight: boolean } {
  const { enabled, intervalMs, onRefresh, paused = false } = options;
  const refreshRef = useRef(onRefresh);
  const inFlightRef = useRef(false);
  const [autoRefreshInFlight, setAutoRefreshInFlight] = useState(false);

  useEffect(() => {
    refreshRef.current = onRefresh;
  }, [onRefresh]);

  const runAutoRefresh = useCallback(async () => {
    if (!enabled || paused || inFlightRef.current || document.visibilityState === "hidden") {
      return;
    }

    inFlightRef.current = true;
    setAutoRefreshInFlight(true);
    try {
      await refreshRef.current();
    } catch {
      // Manual refresh paths surface errors; timer refresh should not spam the console UI.
    } finally {
      inFlightRef.current = false;
      setAutoRefreshInFlight(false);
    }
  }, [enabled, paused]);

  useEffect(() => {
    if (!enabled || paused) {
      return undefined;
    }

    const intervalId = window.setInterval(() => {
      void runAutoRefresh();
    }, intervalMs);

    const refreshOnFocus = () => {
      void runAutoRefresh();
    };
    const refreshOnVisible = () => {
      if (document.visibilityState === "visible") {
        void runAutoRefresh();
      }
    };

    window.addEventListener("focus", refreshOnFocus);
    document.addEventListener("visibilitychange", refreshOnVisible);

    return () => {
      window.clearInterval(intervalId);
      window.removeEventListener("focus", refreshOnFocus);
      document.removeEventListener("visibilitychange", refreshOnVisible);
    };
  }, [enabled, intervalMs, paused, runAutoRefresh]);

  return { autoRefreshInFlight };
}

function formatUpdatedAt(value: Date | null): string {
  if (!value) {
    return "Not loaded";
  }
  return value.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function AutoRefreshControl(props: {
  enabled: boolean;
  intervalSeconds: number;
  lastUpdatedAt: Date | null;
  onEnabledChange: (enabled: boolean) => void;
  paused?: boolean;
  pausedReason?: string;
}): JSX.Element {
  const { enabled, intervalSeconds, lastUpdatedAt, onEnabledChange, paused = false, pausedReason } = props;

  return (
    <Space className="auto-refresh-control" size="small" wrap>
      <Switch size="small" checked={enabled} onChange={onEnabledChange} aria-label="Auto refresh" />
      <Text>Auto refresh</Text>
      <Tag>{intervalSeconds}s</Tag>
      {enabled && paused ? <Tag color="gold">{pausedReason ?? "paused"}</Tag> : null}
      <Text type="secondary">Updated {formatUpdatedAt(lastUpdatedAt)}</Text>
    </Space>
  );
}
