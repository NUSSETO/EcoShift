import { useEffect, useState } from 'react';
import {
    LineChart,
    Line,
    XAxis,
    YAxis,
    CartesianGrid,
    Tooltip,
    ResponsiveContainer,
    ReferenceLine,
} from 'recharts';

const UK = 'Europe/London';

function ukParts(iso) {
    const dt = new Date(iso);
    const parts = new Intl.DateTimeFormat('en-GB', {
        timeZone: UK,
        weekday: 'short',
        day: 'numeric',
        month: 'short',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
        hourCycle: 'h23',
    }).formatToParts(dt);
    const get = (type) => parts.find((p) => p.type === type)?.value ?? '';
    return {
        weekday: get('weekday'),
        day: get('day'),
        month: get('month'),
        hour: get('hour'),
        minute: get('minute'),
    };
}

function formatUkTime(iso) {
    const p = ukParts(iso);
    return `${p.weekday} ${p.day} ${p.month}, ${p.hour}:${p.minute}`;
}

function useChartColors() {
    const read = () => {
        const dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
        return dark
            ? { measured: '#6aa9ff', forecast: '#f0a05a', quiet: '#a3aba2', line: '#343a34', text: '#e9ece6', card: '#1e221e' }
            : { measured: '#1f6fd6', forecast: '#c2570c', quiet: '#626a63', line: '#dfe2da', text: '#1f2420', card: '#ffffff' };
    };
    const [colors, setColors] = useState(read);
    useEffect(() => {
        const mq = window.matchMedia('(prefers-color-scheme: dark)');
        const onChange = () => setColors(read());
        mq.addEventListener('change', onChange);
        return () => mq.removeEventListener('change', onChange);
    }, []);
    return colors;
}

// 24 hours: clock times. 7 days: day names. The month: dates.
function tickText(p, timeRange) {
    if (timeRange === '24H') return `${p.hour}:${p.minute}`;
    if (p.hour !== '00') return '';
    return timeRange === '7D' ? `${p.weekday} ${p.day}` : `${p.day} ${p.month}`;
}

function prepareChartData(timeseries, metricType, timeRange) {
    if (!timeseries) return [];

    const points = timeseries.map((item) => {
        const p = ukParts(item.timestamp);
        const rawActual = item[metricType]?.actual;
        const rawPredicted = item[metricType]?.predicted;
        return {
            timestamp: item.timestamp,
            tick: tickText(p, timeRange),
            fullDate: formatUkTime(item.timestamp),
            actual: rawActual != null && Number.isFinite(rawActual) ? rawActual : null,
            predicted: rawPredicted != null && Number.isFinite(rawPredicted) ? rawPredicted : null,
        };
    });

    let lastActualIdx = -1;
    for (let i = points.length - 1; i >= 0; i--) {
        if (points[i].actual != null) {
            lastActualIdx = i;
            break;
        }
    }
    if (lastActualIdx >= 0) {
        const hasFuture = points.slice(lastActualIdx + 1).some((pt) => pt.predicted != null);
        if (hasFuture) points[lastActualIdx].predicted = points[lastActualIdx].actual;
    }
    return points;
}

function ChartTooltip({ active, payload, unit, decimals }) {
    if (!active || !payload || !payload.length) return null;
    const row = payload[0].payload;
    const measured = row.actual;
    const forecast = row.predicted;
    const value = measured != null ? measured : forecast;
    const kind = measured != null ? 'Measured' : (forecast != null ? 'Forecast' : null);
    return (
        <div className="chart-tooltip">
            <p>{row.fullDate}</p>
            {kind == null || value == null ? (
                <p>No reading</p>
            ) : (
                <p>{kind}: {value.toLocaleString('en-GB', { minimumFractionDigits: decimals, maximumFractionDigits: decimals })} {unit}</p>
            )}
        </div>
    );
}

// Names both lines at the border between them, where neither line can run through the words.
function BorderLabel({ viewBox, colors }) {
    return (
        <g fontSize={13} fontWeight={600}>
            <text x={viewBox.x - 8} y={viewBox.y - 8} textAnchor="end" fill={colors.measured}>Measured</text>
            <text x={viewBox.x + 8} y={viewBox.y - 8} fill={colors.forecast}>Forecast</text>
        </g>
    );
}

export default function OverlayChart({ data, metric, timeRange }) {
    const colors = useChartColors();
    const longRange = timeRange !== '24H';
    const chartData = prepareChartData(data, metric, timeRange);
    const hasAnyData = chartData.some((p) => p.actual != null || p.predicted != null);
    const unit = metric === 'energy_draw' ? 'GW' : 'tonnes CO2 per hour';
    const decimals = metric === 'energy_draw' ? 1 : 0;

    if (!hasAnyData) {
        return (
            <div className="chart-empty" role="status">
                <p>No data for this range.</p>
            </div>
        );
    }

    const lastMeasured = chartData.findLast((p) => p.actual != null)?.timestamp;
    const tickByTs = new Map(chartData.map((d) => [d.timestamp, d.tick]));
    const ticks = longRange
        ? chartData.filter((d) => d.tick).map((d) => d.timestamp)
        : undefined;

    return (
        <div className="chart-fill">
            <ResponsiveContainer width="100%" height="100%">
                <LineChart data={chartData} margin={{ top: 28, right: 28, left: 8, bottom: 4 }}>
                    <CartesianGrid stroke={colors.line} vertical={false} />
                    <XAxis
                        dataKey="timestamp"
                        ticks={ticks}
                        interval="preserveStart"
                        minTickGap={longRange ? 20 : 36}
                        tickFormatter={(value) => tickByTs.get(value) || ''}
                        stroke={colors.quiet}
                        tick={{ fill: colors.quiet, fontSize: 12 }}
                        tickMargin={8}
                        axisLine={false}
                    />
                    <YAxis
                        stroke={colors.quiet}
                        tick={{ fill: colors.quiet, fontSize: 12 }}
                        axisLine={false}
                        tickLine={false}
                        width={metric === 'energy_draw' ? 48 : 56}
                        tickCount={6}
                        tickFormatter={(value) => value.toLocaleString('en-GB')}
                        label={{
                            value: unit,
                            angle: -90,
                            position: 'insideLeft',
                            fill: colors.quiet,
                            fontSize: 12,
                        }}
                    />
                    <Tooltip content={<ChartTooltip unit={unit} decimals={decimals} />} />
                    {lastMeasured && (
                        <ReferenceLine
                            x={lastMeasured}
                            stroke={colors.quiet}
                            strokeWidth={1}
                            label={<BorderLabel colors={colors} />}
                        />
                    )}
                    <Line
                        type="monotone"
                        dataKey="actual"
                        stroke={colors.measured}
                        strokeWidth={2}
                        dot={false}
                        activeDot={{ r: 4, fill: colors.measured, strokeWidth: 0 }}
                        connectNulls={false}
                        isAnimationActive={false}
                    />
                    <Line
                        type="monotone"
                        dataKey="predicted"
                        stroke={colors.forecast}
                        strokeWidth={2}
                        strokeDasharray="5 5"
                        dot={false}
                        activeDot={{ r: 4, fill: colors.forecast, strokeWidth: 0 }}
                        connectNulls={true}
                        isAnimationActive={false}
                    />
                </LineChart>
            </ResponsiveContainer>
        </div>
    );
}
