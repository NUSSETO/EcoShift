import { useState, useEffect, useRef } from 'react';

export function useTaiwanData(active = true) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [retryToken, setRetryToken] = useState(0);

  const failCountRef = useRef(0);
  const timeoutIdRef = useRef(null);
  const hasDataRef = useRef(false);
  const fastPollRef = useRef(false);

  useEffect(() => {
    if (!active) return undefined;

    let isMounted = true;
    let abortController = null;

    setError(null);
    failCountRef.current = 0;
    if (!hasDataRef.current) setLoading(true);

    async function fetchData(isBackground = false) {
      if (!isBackground && !hasDataRef.current) setLoading(true);

      if (abortController) abortController.abort();
      const currentController = new AbortController();
      abortController = currentController;
      let wasAborted = false;

      try {
        const baseUrl = import.meta.env.VITE_API_URL ?? 'http://localhost:8000';
        const res = await fetch(`${baseUrl}/api/v1/taiwan`, {
          signal: currentController.signal,
        });

        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }

        const jsonData = await res.json();
        if (isMounted) {
          setData(jsonData);
          hasDataRef.current = true;
          setError(null);
          failCountRef.current = 0;
          // At the start the server answers with the last saved numbers while it fetches the new ones.
          fastPollRef.current = Boolean(jsonData?.refresh_in_progress);
        }
      } catch (err) {
        if (err.name === 'AbortError') {
          wasAborted = true;
          return;
        }
        if (isMounted) {
          setError(err.message || '無法連線至伺服器');
          failCountRef.current += 1;
          fastPollRef.current = false;
        }
      } finally {
        if (!wasAborted && isMounted) {
          setLoading(false);
          scheduleNext();
        }
      }
    }

    function scheduleNext() {
      if (!isMounted) return;
      if (timeoutIdRef.current) clearTimeout(timeoutIdRef.current);

      const baseInterval = fastPollRef.current ? 3000 : 60000;
      let nextDelay = baseInterval;
      if (failCountRef.current > 0) {
        const firstRetry = hasDataRef.current ? baseInterval * 2 : 5000;
        nextDelay = Math.min(firstRetry * Math.pow(2, failCountRef.current - 1), 15 * 60 * 1000);
      }

      timeoutIdRef.current = setTimeout(() => {
        fetchData(true);
      }, nextDelay);
    }

    fetchData(false);

    return () => {
      isMounted = false;
      if (abortController) abortController.abort();
      if (timeoutIdRef.current) clearTimeout(timeoutIdRef.current);
    };
  }, [active, retryToken]);

  const retry = () => setRetryToken((t) => t + 1);

  return { data, loading, error, retry };
}
