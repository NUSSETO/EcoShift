import { useState, useEffect, useRef } from 'react';

export function useData(timeRange = '24H') {
    const [data, setData] = useState(null);
    const [loading, setLoading] = useState(true);
    const [isRefreshing, setIsRefreshing] = useState(false);
    const [error, setError] = useState(null);
    const [lastUpdated, setLastUpdated] = useState(null);
    // Which range the current `data` belongs to (it can lag behind `timeRange`
    // while a newly selected range is loading, or if that request failed)
    const [dataRange, setDataRange] = useState(null);
    // Bumping this re-runs the effect: used by the manual Retry button
    const [retryToken, setRetryToken] = useState(0);
    
    // Use refs to track values that shouldn't trigger re-renders or effect re-runs
    const failCountRef = useRef(0);
    const timeoutIdRef = useRef(null);
    const backendRefreshRef = useRef(false);
    const hasDataRef = useRef(false);

    useEffect(() => {
        let isMounted = true;
        let abortController = null;

        // Reset state on timeRange change
        setLoading(true);
        setIsRefreshing(false);
        setError(null);
        failCountRef.current = 0;
        backendRefreshRef.current = false;

        async function fetchData(isBackground = false) {
            if (isBackground) {
                setIsRefreshing(true);
            } else {
                setLoading(true);
            }

            // Cancel any ongoing fetch
            if (abortController) {
                abortController.abort();
            }
            const currentController = new AbortController();
            abortController = currentController;
            let wasAborted = false;

            try {
                const baseUrl = import.meta.env.VITE_API_URL || 'http://localhost:8000';
                const res = await fetch(`${baseUrl}/api/v1/metrics/timeseries?range=${timeRange}`, {
                    signal: currentController.signal
                });

                if (!res.ok) {
                    // Try to parse error message from the unified schema ({error})
                    // or FastAPI's default error body ({detail}).
                    let errMsg = `HTTP error! status: ${res.status}`;
                    try {
                        const errJson = await res.json();
                        if (errJson?.error) {
                            errMsg = errJson.error;
                        } else if (typeof errJson?.detail === 'string') {
                            errMsg = errJson.detail;
                        }
                    } catch {
                        // Body was not JSON; keep the status-based message
                    }
                    throw new Error(errMsg);
                }

                const jsonData = await res.json();

                if (isMounted) {
                    setData(jsonData);
                    hasDataRef.current = true;
                    setDataRange(timeRange);
                    setError(null);
                    setLastUpdated(new Date());
                    failCountRef.current = 0; // Reset fail count on success
                    backendRefreshRef.current = Boolean(jsonData?.metadata?.data_refresh_in_progress);
                }
            } catch (err) {
                if (err.name === 'AbortError') {
                    wasAborted = true;
                    return;
                }
                if (isMounted) {
                    setError(err.message || "Failed to fetch data");
                    failCountRef.current += 1;
                }
            } finally {
                if (!wasAborted && isMounted) {
                    setLoading(false);
                    setIsRefreshing(false);
                    scheduleNext();
                }
            }
        }

        function scheduleNext() {
            if (!isMounted) return;
            if (timeoutIdRef.current) {
                clearTimeout(timeoutIdRef.current);
            }

            // Poll sooner while the backend is catching up on stale data.
            const baseInterval = backendRefreshRef.current ? 15000 : 60000;
            let nextDelay = baseInterval;
            if (failCountRef.current > 0) {
                // Exponential backoff, max 15 minutes. With nothing on screen yet the
                // server is probably still starting, so begin at 5s instead of 120s.
                const firstRetry = hasDataRef.current ? baseInterval * 2 : 5000;
                nextDelay = Math.min(firstRetry * Math.pow(2, failCountRef.current - 1), 15 * 60 * 1000);
            }

            timeoutIdRef.current = setTimeout(() => {
                fetchData(true);
            }, nextDelay);
        }

        // Initial fetch (first-time, loading=true)
        fetchData(false);

        return () => {
            isMounted = false;
            if (abortController) {
                abortController.abort();
            }
            if (timeoutIdRef.current) {
                clearTimeout(timeoutIdRef.current);
            }
        };
    }, [timeRange, retryToken]);

    const retry = () => setRetryToken(t => t + 1);

    return { data, dataRange, loading, isRefreshing, error, lastUpdated, retry };
}
