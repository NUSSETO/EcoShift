// Times of the Taiwan page, always in Taiwan time.

const TW = 'Asia/Taipei';
export const ONE_HOUR_MS = 60 * 60 * 1000;

function twParts(isoOrMs) {
  const dt = new Date(isoOrMs);
  const parts = new Intl.DateTimeFormat('zh-TW', {
    timeZone: TW,
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
    hourCycle: 'h23',
  }).formatToParts(dt);
  const get = (type) => parts.find((p) => p.type === type)?.value ?? '';
  return {
    month: get('month'),
    day: get('day'),
    hour: get('hour'),
    minute: get('minute'),
  };
}

export function formatTwClock(isoOrMs) {
  const p = twParts(isoOrMs);
  return `${p.hour}:${p.minute}`;
}

export function formatTwMonthDayClock(isoOrMs) {
  const p = twParts(isoOrMs);
  return `${p.month}/${p.day} ${p.hour}:${p.minute}`;
}

// Full hours between two times, every `step` hours counted from midnight in Taiwan (always UTC+8).
export function twHourTicks(startMs, endMs, step) {
  const stepMs = step * ONE_HOUR_MS;
  const offset = 8 * ONE_HOUR_MS;
  const ticks = [];
  for (let t = Math.ceil((startMs + offset) / stepMs) * stepMs - offset; t <= endMs; t += stepMs) ticks.push(t);
  return ticks;
}

function formatTwAge(ms) {
  const minutes = Math.max(0, Math.round(ms / 60000));
  if (minutes < 1) return '剛剛';
  if (minutes < 60) return `${minutes} 分鐘前`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} 小時前`;
  const days = Math.round(hours / 24);
  return `${days} 天前`;
}

export function taiwanDataStatus(latestIso, nowMs) {
  if (!latestIso) return { text: '', stale: false };
  const ts = new Date(latestIso).getTime();
  if (!Number.isFinite(ts)) return { text: '', stale: false };
  const ageMs = Math.max(0, nowMs - ts);
  const hoursOld = ageMs / ONE_HOUR_MS;
  if (hoursOld > 2) {
    return {
      text: `資料已逾 ${Math.floor(hoursOld)} 小時（${formatTwClock(latestIso)} 台灣時間）`,
      stale: true,
    };
  }
  return {
    text: `${formatTwClock(latestIso)} 台灣時間・${formatTwAge(ageMs)}`,
    stale: false,
  };
}
