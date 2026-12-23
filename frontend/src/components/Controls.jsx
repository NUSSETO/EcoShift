export default function Controls({ timeRange, setTimeRange, metric, setMetric }) {
    return (
        <div className="controls">
            <div className="segmented" role="group" aria-label="Metric">
                <button
                    type="button"
                    aria-pressed={metric === 'energy_draw'}
                    onClick={() => setMetric('energy_draw')}
                >
                    Demand
                </button>
                <button
                    type="button"
                    aria-pressed={metric === 'carbon_emissions'}
                    onClick={() => setMetric('carbon_emissions')}
                >
                    CO2
                </button>
            </div>
            <div className="segmented" role="group" aria-label="Time range">
                <button
                    type="button"
                    aria-pressed={timeRange === '24H'}
                    onClick={() => setTimeRange('24H')}
                >
                    24 hours
                </button>
                <button
                    type="button"
                    aria-pressed={timeRange === '7D'}
                    onClick={() => setTimeRange('7D')}
                >
                    7 days
                </button>
                <button
                    type="button"
                    aria-pressed={timeRange === 'MTD'}
                    onClick={() => setTimeRange('MTD')}
                >
                    This month
                </button>
            </div>
        </div>
    );
}
