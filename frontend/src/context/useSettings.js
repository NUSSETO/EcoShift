import { createContext, useContext } from 'react';

// Context object and hook live in a non-component module so that
// SettingsContext.jsx only exports components (keeps React Fast Refresh working).
export const SettingsContext = createContext();

// API data is always in base units (kWh / kgCO2). In 'large' display mode the
// Settings store thresholds in MWh / Tonnes, so convert them back before use.
// Rounding eliminates IEEE-754 drift (e.g. 0.29 * 1000 === 289.99999999999994).
export function toBaseUnit(value, unitPreference) {
    return unitPreference === 'large' ? Number((value * 1000).toFixed(6)) : value;
}

export function useSettings() {
    return useContext(SettingsContext);
}
