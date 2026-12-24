import { useEffect, useState } from 'react';

// A drawn chart cannot use CSS variables everywhere, so the colors are read from the stylesheet.
function readColors() {
  const style = getComputedStyle(document.documentElement);
  const pick = (name) => style.getPropertyValue(name).trim();
  return {
    measured: pick('--look-accent'),
    forecast: pick('--forecast'),
    quiet: pick('--look-quiet'),
    line: pick('--look-line'),
    soft: pick('--look-soft'),
  };
}

export function useChartColors() {
  const [colors, setColors] = useState(readColors);
  useEffect(() => {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = () => setColors(readColors());
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);
  return colors;
}
