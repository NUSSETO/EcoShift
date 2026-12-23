import { useEffect, useState } from 'react';
import '../index.css';

export default function SkeletonDashboard() {
    const [showWakeHint, setShowWakeHint] = useState(false);

    useEffect(() => {
        const timerId = setTimeout(() => setShowWakeHint(true), 5000);
        return () => clearTimeout(timerId);
    }, []);

    return (
        <div className="dashboard-container skeleton-fade-in">
            {/* Controls skeleton */}
            <div className="controls-section">
                <div className="controls-container">
                    <div className="control-group">
                        <div className="skeleton" style={{ width: '80px', height: '12px', borderRadius: '4px' }} />
                        <div className="skeleton" style={{ width: '180px', maxWidth: '100%', height: '36px', borderRadius: '8px' }} />
                    </div>
                    <div className="control-group">
                        <div className="skeleton" style={{ width: '80px', height: '12px', borderRadius: '4px' }} />
                        <div className="skeleton" style={{ width: '180px', maxWidth: '100%', height: '36px', borderRadius: '8px' }} />
                    </div>
                </div>
            </div>

            {showWakeHint && (
                <p className="skeleton-wake-hint" role="status">
                    Waking up the server. This can take about a minute.
                </p>
            )}

            {/* Chart skeleton */}
            <div className="chart-container glass-panel">
                <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: '1.5rem' }}>
                    <div className="skeleton skeleton-title" style={{ margin: 0, width: '180px' }} />
                    <div className="skeleton" style={{ width: '20px', height: '20px', borderRadius: '50%' }} />
                </div>
                <div className="skeleton skeleton-chart-bar" />
                <div style={{ marginTop: '1.5rem', borderTop: '1px solid rgba(255, 255, 255, 0.05)', paddingTop: '1rem' }}>
                    <div className="skeleton skeleton-text" style={{ width: '80%', height: '10px', margin: '0 auto' }} />
                </div>
            </div>
        </div>
    );
}
