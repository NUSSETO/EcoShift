export default function Controls({ timeRange, setTimeRange, metric, setMetric }) {
    return (
        <div className="controls">
            <div className="segmented" role="group" aria-label="指標">
                <button
                    type="button"
                    aria-pressed={metric === 'energy_draw'}
                    onClick={() => setMetric('energy_draw')}
                >
                    用電
                </button>
                <button
                    type="button"
                    aria-pressed={metric === 'carbon_emissions'}
                    onClick={() => setMetric('carbon_emissions')}
                >
                    二氧化碳
                </button>
            </div>
            <div className="segmented" role="group" aria-label="時間範圍">
                <button
                    type="button"
                    aria-pressed={timeRange === '24H'}
                    onClick={() => setTimeRange('24H')}
                >
                    過去 24 小時
                </button>
                <button
                    type="button"
                    aria-pressed={timeRange === '7D'}
                    onClick={() => setTimeRange('7D')}
                >
                    7 天
                </button>
                <button
                    type="button"
                    aria-pressed={timeRange === 'MTD'}
                    onClick={() => setTimeRange('MTD')}
                >
                    這個月
                </button>
            </div>
        </div>
    );
}
