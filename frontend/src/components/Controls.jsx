import { useSettings } from '../context/useSettings';
export default function Controls({ timeRange, setTimeRange, metric, setMetric }) {
    const { settings } = useSettings();
    const isLarge = settings.unitPreference === 'large';

    return (
        <div className="controls-container">
            <div className="control-group">
                <span id="time-range-label" className="control-label">Time Range</span>
                <div className="segmented-control" role="group" aria-labelledby="time-range-label">
                    <button
                        type="button"
                        aria-pressed={timeRange === '24H'}
                        className={timeRange === '24H' ? 'active' : ''}
                        onClick={() => setTimeRange('24H')}
                    >
                        24H
                    </button>
                    <button
                        type="button"
                        aria-pressed={timeRange === '7D'}
                        className={timeRange === '7D' ? 'active' : ''}
                        onClick={() => setTimeRange('7D')}
                    >
                        7 Days
                    </button>
                    <button
                        type="button"
                        aria-pressed={timeRange === 'MTD'}
                        className={timeRange === 'MTD' ? 'active' : ''}
                        onClick={() => setTimeRange('MTD')}
                    >
                        MTD
                    </button>
                </div>
            </div>

            <div className="control-group">
                <span id="metric-label" className="control-label">Metric</span>
                <div className="segmented-control" role="group" aria-labelledby="metric-label">
                    <button
                        type="button"
                        aria-pressed={metric === 'energy_draw'}
                        className={metric === 'energy_draw' ? 'active' : ''}
                        onClick={() => setMetric('energy_draw')}
                    >
                        Energy Draw {isLarge ? '(MWh)' : '(kWh)'}
                    </button>
                    <button
                        type="button"
                        aria-pressed={metric === 'carbon_emissions'}
                        className={metric === 'carbon_emissions' ? 'active' : ''}
                        onClick={() => setMetric('carbon_emissions')}
                    >
                        Carbon Emissions {isLarge ? '(Tonnes CO₂)' : '(kgCO₂)'}
                    </button>
                </div>
            </div>
        </div>
    );
}
