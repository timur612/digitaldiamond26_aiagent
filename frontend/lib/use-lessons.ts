"use client";

import { useEffect, useState } from "react";
import { api, errorText } from "./api";
import type { Lesson } from "./types";

export function useLessons(start: string, end: string, enabled: boolean) {
  const [version, setVersion] = useState(0);
  const [state, setState] = useState<{ key: string; lessons: Lesson[]; error: string | null }>();
  const key = `${start}/${end}/${version}`;

  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    api.schedule(start, end, controller.signal).then(
      ({ lessons }) => setState({ key, lessons, error: null }),
      error => { if (!controller.signal.aborted) setState({ key, lessons: [], error: errorText(error) }); },
    );
    return () => controller.abort();
  }, [enabled, start, end, key]);

  const current = state?.key === key && enabled ? state : null;
  return {
    lessons: current?.lessons ?? [], error: current?.error ?? null, loading: !current,
    retry: () => setVersion(value => value + 1),
  };
}
