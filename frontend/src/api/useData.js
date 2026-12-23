import { useState, useEffect, useRef } from 'react';

export function useData(timeRange = '24H', active = true) {
    const [data, setData] = useState(null);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState(null);
    const [dataRange, setDataRange] = useState(null);
    const [retryToken, setRetryToken] = useState(0);

    const failCountRef = useRef(0);
    const timeoutIdRef = useRef(null);
    const backendRefreshRef = useRef(false);
    const hasDataRef = useRef(false);

    useEffect(() => {
        if (!active) return undefined;

        let isMounted = true;
        let abortController = null;

        setError(null);
        failCountRef.current = 0;
        backendRefreshRef.current = false;
        if (!hasDataRef.current) setLoading(true);

        async function fetchData(isBackground = false) {
            if (!isBackground && !hasDataRef.current) setLoading(true);

            if (abortController) abortController.abort();
            const currentController = new AbortController();
            abortController = currentController;
            let wasAborted = false;

            try {
                const baseUrl = import.meta.env.VITE_API_URL ?? 'http://localhost:8000';
                const res = await fetch(`${baseUrl}/api/v1/metrics/timeseries?range=${timeRange}`, {
                    signal: currentController.signal
                });

                if (!res.ok) {
                    let errMsg = `HTTP error! status: ${res.status}`;
                    try {
                        const errJson = await res.json();
                        if (errJson?.error) errMsg = errJson.error;
                        else if (typeof errJson?.detail === 'string') errMsg = errJson.detail;
                    } catch {
                        // Body was not JSON
                    }
                    throw new Error(errMsg);
                }

                const jsonData = await res.json();

                if (isMounted) {
                    setData(jsonData);
                    hasDataRef.current = true;
                    setDataRange(timeRange);
                    setError(null);
                    failCountRef.current = 0;
                    backendRefreshRef.current = Boolean(jsonData?.metadata?.data_refresh_in_progress);
                }
            } catch (err) {
                if (err.name === 'AbortError') {
                    wasAborted = true;
                    return;
                }
                if (isMounted) {
                    setError(err.message || 'Failed to fetch data');
                    failCountRef.current += 1;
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

            const baseInterval = backendRefreshRef.current ? 15000 : 60000;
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
    }, [timeRange, retryToken, active]);

    const retry = () => setRetryToken(t => t + 1);

    return { data, dataRange, loading, error, retry };
}
