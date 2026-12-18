import { useLayoutEffect, useRef, useState } from "react";
import { streamAiAnalysis, type StreamAiCallbacks } from "@/api/service";

type StreamHandlers = Partial<StreamAiCallbacks> & {
  onStart: () => void;
  onError: () => void;
};

export function useWoundAiStream(woundId: number) {
  const [isStreaming, setIsStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const currentWoundId = useRef<number | null>(null);

  useLayoutEffect(() => {
    currentWoundId.current = woundId;
    setIsStreaming(false);
    return () => {
      currentWoundId.current = null;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [woundId]);

  const runStream = async (
    params: Parameters<typeof streamAiAnalysis>[0],
    handlers: StreamHandlers,
  ) => {
    const requestWoundId = params.wound.id;
    if (currentWoundId.current !== requestWoundId || abortRef.current) return;

    const controller = new AbortController();
    abortRef.current = controller;
    // Controller identity also rejects delayed events after switching away and back.
    const isCurrent = () =>
      currentWoundId.current === requestWoundId &&
      abortRef.current === controller &&
      !controller.signal.aborted;

    let receivedVerdict = false;
    let hasContent = false;
    let completed = false;
    setIsStreaming(true);
    try {
      handlers.onStart();
      await streamAiAnalysis(
        params,
        {
          onStage: (steps) => {
            if (isCurrent() && !completed) handlers.onStage?.(steps);
          },
          onVerification: (verification) => {
            if (!isCurrent() || completed) return;
            receivedVerdict = true;
            handlers.onVerification?.(verification);
          },
          onChunk: (text) => {
            if (!isCurrent() || !receivedVerdict || completed) return;
            hasContent = !!text.trim();
            handlers.onChunk?.(text);
          },
          onCharts: (charts) => {
            if (isCurrent() && receivedVerdict && !completed) handlers.onCharts?.(charts);
          },
          onCitations: (citations) => {
            if (isCurrent() && receivedVerdict && !completed) handlers.onCitations?.(citations);
          },
          onDone: (duration) => {
            if (!isCurrent() || !receivedVerdict || !hasContent || completed) return;
            completed = true;
            handlers.onDone?.(duration);
          },
        },
        controller.signal,
      );
      if (isCurrent() && !completed) handlers.onError();
    } catch {
      if (isCurrent() && !completed) handlers.onError();
    } finally {
      if (isCurrent()) {
        abortRef.current = null;
        setIsStreaming(false);
      }
    }
  };

  return { isStreaming, runStream };
}
