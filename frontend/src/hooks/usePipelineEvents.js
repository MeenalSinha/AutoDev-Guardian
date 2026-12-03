import { useEffect, useRef, useState } from 'react';
import { getApiBase, tokenStore } from '../services/apiClient';

const TERMINAL_TYPES = new Set(['job_completed', 'job_failed', 'job_cancelled']);

export function parseSseChunk(buffer, onFrame) {
  let remaining = buffer;
  while (true) {
    const sepIdx = remaining.search(/\r?\n\r?\n/);
    if (sepIdx === -1) break;
    const rawBlock = remaining.slice(0, sepIdx);
    const sepMatch = remaining.slice(sepIdx).match(/^\r?\n\r?\n/);
    remaining = remaining.slice(sepIdx + (sepMatch ? sepMatch[0].length : 2));

    if (!rawBlock.trim()) continue;
    const lines = rawBlock.split(/\r?\n/);
    if (lines.every((l) => l.startsWith(':'))) {
      onFrame({ heartbeat: true });
      continue;
    }

    let id = null;
    let event = 'message';
    const dataLines = [];
    for (const line of lines) {
      if (line.startsWith(':')) continue;
      const colon = line.indexOf(':');
      const field = colon === -1 ? line : line.slice(0, colon);
      const val = colon === -1 ? '' : line.slice(colon + 1).replace(/^ /, '');
      if (field === 'id') id = val;
      else if (field === 'event') event = val;
      else if (field === 'data') dataLines.push(val);
    }

    if (dataLines.length > 0) {
      const rawData = dataLines.join('\n');
      let parsed = rawData;
      try {
        parsed = JSON.parse(rawData);
      } catch {
        // Keep plain text payload if not JSON
      }
      onFrame({ id, event, data: parsed, heartbeat: false });
    }
  }
  return remaining;
}

export function usePipelineEvents(jobId, { enabled = true, onEvent } = {}) {
  const [status, setStatus] = useState('idle'); // idle | connecting | live | reconnecting | closed | error
  const [events, setEvents] = useState([]);
  const [lastEventAt, setLastEventAt] = useState(null);
  const [error, setError] = useState(null);

  const seenIdsRef = useRef(new Set());
  const lastEventIdRef = useRef(null);
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;

  useEffect(() => {
    if (!jobId || !enabled) {
      setStatus('idle');
      return;
    }

    seenIdsRef.current = new Set();
    lastEventIdRef.current = null;
    setEvents([]);
    setError(null);

    let cancelled = false;
    let retryTimer = null;
    let attempt = 0;
    let activeController = null;

    const connect = async () => {
      if (cancelled) return;
      const token = tokenStore.get();
      if (!token) {
        setStatus('error');
        setError('Authentication token missing for SSE stream.');
        return;
      }

      setStatus(attempt === 0 ? 'connecting' : 'reconnecting');
      activeController = new AbortController();
      const base = getApiBase();
      const url = `${base}/jobs/${encodeURIComponent(jobId)}/events`;
      const headers = {
        Accept: 'text/event-stream',
        Authorization: `Bearer ${token}`,
        ...(lastEventIdRef.current ? { 'Last-Event-ID': lastEventIdRef.current } : {}),
      };

      try {
        const res = await fetch(url, { headers, signal: activeController.signal });
        if (!res.ok) {
          throw new Error(`SSE stream HTTP ${res.status}`);
        }
        if (!res.body || typeof res.body.getReader !== 'function') {
          throw new Error('ReadableStream not supported by browser environment.');
        }

        attempt = 0;
        setStatus('live');
        setError(null);

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let terminalSeen = false;

        while (!cancelled) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          buffer = parseSseChunk(buffer, (frame) => {
            const nowIso = new Date().toISOString();
            setLastEventAt(nowIso);
            if (frame.heartbeat) return;

            if (frame.id) {
              if (seenIdsRef.current.has(frame.id)) return;
              seenIdsRef.current.add(frame.id);
              lastEventIdRef.current = frame.id;
            }

            if (
              frame.event === 'job_snapshot' &&
              frame.data &&
              typeof frame.data === 'object' &&
              frame.data.terminal
            ) {
              terminalSeen = true;
            }
            if (TERMINAL_TYPES.has(frame.event)) {
              terminalSeen = true;
            }

            setEvents((prev) => [...prev.slice(-199), frame]);
            if (typeof onEventRef.current === 'function') {
              onEventRef.current(frame);
            }
          });
        }

        if (cancelled || terminalSeen) {
          if (!cancelled) setStatus('closed');
          return;
        }
      } catch (err) {
        if (cancelled || err?.name === 'AbortError') return;
        setError(err?.message || 'SSE connection interrupted');
      }

      if (!cancelled) {
        attempt += 1;
        const delayMs = Math.min(10000, 1000 * attempt);
        setStatus('reconnecting');
        retryTimer = setTimeout(connect, delayMs);
      }
    };

    connect();

    return () => {
      cancelled = true;
      if (retryTimer) clearTimeout(retryTimer);
      if (activeController) activeController.abort();
    };
  }, [jobId, enabled]);

  return { status, events, lastEventAt, error };
}
