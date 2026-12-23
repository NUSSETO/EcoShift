import { AlertTriangle, XCircle } from 'lucide-react';
import { useState } from 'react';

/**
 * AlertPanel — renders active alerts in two modes:
 *   mode="header"  → inline card(s) for the top navigation bar (full detail)
 *   mode="default" → full stacked cards (original layout, kept for fallback)
 */
export default function AlertPanel({ alerts, mode = 'default' }) {
    const [dismissedAlerts, setDismissedAlerts] = useState(new Set());

    if (!alerts || alerts.length === 0) return null;

    const visibleAlerts = alerts.filter(alert => !dismissedAlerts.has(alert.alert_id));

    if (visibleAlerts.length === 0) return null;

    const handleDismiss = (alertId) => {
        setDismissedAlerts(prev => new Set(prev).add(alertId));
    };

    const formatTime = (ts) =>
        new Date(ts).toLocaleDateString([], { month: 'short', day: 'numeric' }) +
        ' · ' +
        new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' });

    /* ── Inline header cards — compact single-row layout ── */
    if (mode === 'header') {
        return (
            <div className="header-alert-panel" role="region" aria-label="Active alerts" aria-live="polite">
                {visibleAlerts.map((alert) => (
                    <div
                        key={alert.alert_id}
                        role="alert"
                        className={`header-alert-card ${alert.severity === 'CRITICAL' ? 'critical' : 'warning'}`}
                    >
                        <AlertTriangle size={13} className="header-alert-icon" aria-hidden="true" />
                        <span className="header-alert-type">{alert.type.replace(/_/g, ' ')}</span>
                        <span className="header-alert-sep" aria-hidden="true">—</span>
                        <span className="header-alert-message">{alert.message}</span>
                        <span className="header-alert-time">{formatTime(alert.timestamp)}</span>
                        <button
                            type="button"
                            className="header-alert-close"
                            onClick={() => handleDismiss(alert.alert_id)}
                            aria-label="Dismiss alert"
                        >
                            <XCircle size={13} aria-hidden="true" />
                        </button>
                    </div>
                ))}
            </div>
        );
    }

    /* ── Full stacked cards (default) ── */
    return (
        <div className="alert-panel" role="region" aria-label="Active alerts" aria-live="polite">
            {visibleAlerts.map((alert) => (
                <div
                    key={alert.alert_id}
                    role="alert"
                    className={`alert-toast ${alert.severity === 'CRITICAL' ? 'critical' : 'warning'}`}
                >
                    <div className="alert-icon" aria-hidden="true">
                        <AlertTriangle size={24} />
                    </div>
                    <div className="alert-content">
                        <h4>{alert.type.replace(/_/g, ' ')}</h4>
                        <p>{alert.message}</p>
                        <span className="alert-time">
                            {new Date(alert.timestamp).toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' }) + ' ' +
                             new Date(alert.timestamp).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' })}
                        </span>
                    </div>
                    <button
                        type="button"
                        className="alert-close"
                        onClick={() => handleDismiss(alert.alert_id)}
                        aria-label="Dismiss alert"
                    >
                        <XCircle size={20} aria-hidden="true" />
                    </button>
                </div>
            ))}
        </div>
    );
}
