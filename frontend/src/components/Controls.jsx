const METRICS = [['energy_draw', '用電'], ['carbon_emissions', '二氧化碳']];
const RANGES = [['24H', '過去 24 小時'], ['7D', '7 天'], ['MTD', '這個月']];

function Choice({ label, options, value, onChange }) {
    return (
        <div className="look-row" role="group" aria-label={label}>
            {options.map(([key, text]) => (
                <button
                    key={key}
                    type="button"
                    className="look-button is-small"
                    aria-pressed={value === key}
                    onClick={() => onChange(key)}
                >
                    {text}
                </button>
            ))}
        </div>
    );
}

export default function Controls({ timeRange, setTimeRange, metric, setMetric, children }) {
    return (
        <div className="controls">
            <Choice label="指標" options={METRICS} value={metric} onChange={setMetric} />
            <Choice label="時間範圍" options={RANGES} value={timeRange} onChange={setTimeRange} />
            {children}
        </div>
    );
}
