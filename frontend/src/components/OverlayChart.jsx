import {
    LineChart,
    Line,
    XAxis,
    YAxis,
    CartesianGrid,
    Tooltip,
    Legend,
    ResponsiveContainer,
    ReferenceLine
} from 'recharts';
import { useSettings } from '../context/useSettings';

function prepareChartData(timeseries, metricType, unitPreference) {
    if (!timeseries) return [];

    const divisor = unitPreference === 'large' ? 1000 : 1;

    const points = timeseries.map(item => {
        const dt = new Date(item.timestamp);

        const isMidnight = dt.getHours() === 0 && dt.getMinutes() === 0;
        const xAxisLabel = isMidnight
            ? dt.toLocaleDateString([], { month: 'short', day: 'numeric' })
            : dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });

        const fullDate = dt.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' })
            + ' '
            + dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZoneName: 'short' });

        const rawActual = item[metricType]?.actual;
        const rawPredicted = item[metricType]?.predicted;
        const hoverSource = rawActual ?? rawPredicted;

        return {
            // Keep the unique UTC ISO timestamp as XAxis key so DST fall-back hours never collide
            timestamp: item.timestamp,
            xAxisLabel: xAxisLabel,
            fullDate: fullDate,
            actual: rawActual != null ? rawActual / divisor : null,
            predicted: rawPredicted != null ? rawPredicted / divisor : null,
            // Preserve null for missing hours so the Y-axis domain is never pulled down to 0
            _hoverTracker: hoverSource != null ? hoverSource / divisor : null,
        };
    });

    // Bridge the visual gap only when a future forecast actually exists: at the
    // transition point (last actual data point), set predicted = actual so the
    // dashed line starts exactly where the solid line ends.
    let lastActualIdx = -1;
    for (let i = points.length - 1; i >= 0; i--) {
        if (points[i].actual != null) {
            lastActualIdx = i;
            break;
        }
    }
    if (lastActualIdx >= 0) {
        const hasFuturePrediction = points.slice(lastActualIdx + 1).some(p => p.predicted != null);
        if (hasFuturePrediction) {
            points[lastActualIdx].predicted = points[lastActualIdx].actual;
        }
    }

    return points;
}

function CustomTooltip({ active, payload, unitLabel, decimals }) {
    if (active && payload && payload.length) {
        const visibleEntries = payload.filter(entry => entry.dataKey !== '_hoverTracker');
        return (
            <div style={{ backgroundColor: 'rgba(11, 15, 25, 0.92)', border: '1px solid #2c3445', borderRadius: '8px', padding: '10px' }}>
                <p style={{ color: '#e6edf3', margin: '0 0 5px 0', fontWeight: 'bold' }}>{payload[0].payload.fullDate}</p>
                {visibleEntries.length === 0 ? (
                    <p style={{ color: '#8b949e', margin: 0 }}>No observation recorded</p>
                ) : (
                    visibleEntries.map((entry, index) => (
                        <p key={`item-${index}`} style={{ color: entry.color, margin: 0 }}>
                            {entry.name}: {entry.value != null ? `${entry.value.toFixed(decimals)} ${unitLabel}` : 'N/A'}
                        </p>
                    ))
                )}
            </div>
        );
    }
    return null;
}

export default function OverlayChart({ data, metric }) {
    const { settings } = useSettings();
    const isLarge = settings.unitPreference === 'large';
    const chartData = prepareChartData(data, metric, settings.unitPreference);
    const hasAnyData = chartData.some(p => p.actual != null || p.predicted != null);

    // Thresholds in Settings are already stored in the active display unit
    // (kWh / kgCO2 in standard mode; MWh / Tonnes CO2 in large mode).
    const alertThreshold = settings.thresholds[metric];
    const decimals = isLarge ? 3 : 2;

    // Unit label for tooltip and Y-axis
    const unitLabel = metric === 'energy_draw'
        ? (isLarge ? 'MWh' : 'kWh')
        : (isLarge ? 'Tonnes CO₂' : 'kgCO₂');

    // Choose colors based on the selected metric
    const actualColor = metric === 'energy_draw' ? '#00e1ff' : '#00ff88';
    const predictedColor = metric === 'energy_draw' ? '#6f7db1' : '#6bb489';

    if (!hasAnyData) {
        return (
            <div className="chart-wrapper chart-empty-state" role="status">
                <p>No data available for this time range.</p>
            </div>
        );
    }

    const labelByTimestamp = new Map(chartData.map(d => [d.timestamp, d.xAxisLabel]));

    const renderCustomActiveDot = (props, color, dataKey) => {
        const { cx, cy, payload } = props;
        if (payload && payload[dataKey] == null) {
            return null;
        }
        return <circle cx={cx} cy={cy} r={6} fill={color} strokeWidth={0} />;
    };

    return (
        <div className="chart-wrapper">
            <ResponsiveContainer width="100%" height="100%">
                <LineChart
                    data={chartData}
                    margin={{
                        top: 20,
                        right: 30,
                        left: 20,
                        bottom: 10,
                    }}
                >
                    <CartesianGrid strokeDasharray="3 3" stroke="#2c3445" vertical={false} />
                    <XAxis
                        dataKey="timestamp"
                        tickFormatter={(value) => labelByTimestamp.get(value) ?? value}
                        stroke="#8b949e"
                        tick={{ fill: '#8b949e' }}
                        tickMargin={10}
                        axisLine={false}
                    />
                    <YAxis
                        stroke="#8b949e"
                        tick={{ fill: '#8b949e' }}
                        axisLine={false}
                        tickLine={false}
                        tickFormatter={(val) => {
                            if (!isLarge) return `${val}`;
                            const num = Number(val);
                            return Math.abs(num) > 0 && Math.abs(num) < 0.1 ? num.toFixed(3) : num.toFixed(2);
                        }}
                        label={{ value: unitLabel, angle: -90, position: 'insideLeft', fill: '#8b949e', fontSize: 12, dx: -5 }}
                    />
                    <Tooltip content={<CustomTooltip unitLabel={unitLabel} decimals={decimals} />} />
                    <Legend wrapperStyle={{ paddingTop: '20px' }} />

                    {/* Threshold Line */}
                    {Number.isFinite(alertThreshold) && (
                        <ReferenceLine
                            y={alertThreshold}
                            label={{ position: 'top', value: 'Threshold', fill: '#ff3366', fontSize: 12 }}
                            stroke="#ff3366"
                            strokeDasharray="3 3"
                            strokeWidth={2}
                        />
                    )}

                    {/* Actual line (solid) */}
                    <Line
                        type="monotone"
                        dataKey="actual"
                        stroke={actualColor}
                        strokeWidth={3}
                        dot={{ r: 4, fill: actualColor, strokeWidth: 0 }}
                        activeDot={(props) => renderCustomActiveDot(props, actualColor, 'actual')}
                        name="Actual"
                        connectNulls={false}
                        isAnimationActive={true}
                    />

                    {/* Predicted line (dashed) overlaying the same axis */}
                    <Line
                        type="monotone"
                        dataKey="predicted"
                        stroke={predictedColor}
                        strokeWidth={3}
                        strokeDasharray="5 5"
                        dot={false}
                        activeDot={(props) => renderCustomActiveDot(props, predictedColor, 'predicted')}
                        name="Predicted"
                        connectNulls={true}
                        isAnimationActive={true}
                    />

                    {/* Invisible tracker line to ensure hover Voronoi nodes exist across entire chart */}
                    <Line
                        type="monotone"
                        dataKey="_hoverTracker"
                        stroke="transparent"
                        dot={false}
                        activeDot={false}
                        isAnimationActive={false}
                        name="_hoverTracker"
                        legendType="none"
                    />
                </LineChart>
            </ResponsiveContainer>
        </div>
    );
}
