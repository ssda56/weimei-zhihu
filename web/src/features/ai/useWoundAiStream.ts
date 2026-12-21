import { useLayoutEffect, useRef, useState } from "react";
import { streamAiAnalysis, type StreamAiCallbacks } from "@/api/service";

type StreamHandlers = Partial<StreamAiCallbacks> & {
  onStart: () => void;
  onError: (error: Error) => void;
};

export function useWoundAiStream(woundId: number) {
  const [isStreaming, setIsStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const currentWoundId = useRef<number | null>(null);
  // Monotonic token: a wound switch, unmount or cancel invalidates every in-flight event.
  const generationRef = useRef(0);

  useLayoutEffect(() => {
    currentWoundId.current = woundId;
    generationRef.current += 1;
    setIsStreaming(false);
    return () => {
      generationRef.current += 1;
      currentWoundId.current = null;
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [woundId]);

  /** Safely stop the current stream; late events of that request are dropped for good. */
  const cancelStream = () => {
    generationRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    setIsStreaming(false);
  };

  const runStream = async (
    params: Parameters<typeof streamAiAnalysis>[0],
    handlers: StreamHandlers,
  ) => {
    const requestWoundId = params.wound.id;
    if (currentWoundId.current !== requestWoundId || abortRef.current) return;

    const controller = new AbortController();
    const reqGen = generationRef.current;
    abortRef.current = controller;
    // A request stays current only for its own wound, generation and controller:
    // switching A -> B -> A or cancelling drops every delayed event of the old request.
    const isCurrent = () =>
      currentWoundId.current === requestWoundId &&
      generationRef.current === reqGen &&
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
          onDone: (duration, meta) => {
            if (!isCurrent() || !receivedVerdict || !hasContent || completed) return;
            completed = true;
            handlers.onDone?.(duration, meta);
          },
          onError: (error) => {
            if (!isCurrent() || completed) return;
            completed = true;
            handlers.onError(error);
          },
        },
        controller.signal,
      );
      if (isCurrent() && !completed) {
        handlers.onError(new Error("分析流连接异常中断，请重试。"));
      }
    } catch (error) {
      if (isCurrent() && !completed) {
        handlers.onError(error instanceof Error ? error : new Error("分析未完成，请重试。"));
      }
    } finally {
      if (isCurrent()) {
        abortRef.current = null;
        setIsStreaming(false);
      }
    }
  };

  return { isStreaming, runStream, cancelStream };
}
