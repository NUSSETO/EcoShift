import { useState, useEffect } from 'react';
import { SettingsContext } from './useSettings';

export function SettingsProvider({ children }) {
    // Load from localStorage, merged over defaults so that an older or partial
    // saved object (e.g. missing thresholds) can never crash the dashboard.
    const loadSettings = () => {
        const defaults = {
            unitPreference: 'standard', // 'standard' or 'large'
            thresholds: {
                energy_draw: 300,       // kWh — matches backend PEAK_GRID_DRAW default
                carbon_emissions: 60    // kgCO2 — matches backend MAX_CARBON_EMISSIONS default
            }
        };
        try {
            // localStorage can throw (private browsing, disabled storage)
            const saved = localStorage.getItem('ecoshift_settings');
            if (!saved) return defaults;
            const parsed = JSON.parse(saved);
            if (!parsed || typeof parsed !== 'object') return defaults;
            const unitPreference = parsed.unitPreference === 'large' ? 'large' : 'standard';
            const pick = (key) => {
                const raw = parsed.thresholds?.[key];
                // Reject null / '' / booleans (Number() turns them into 0 or 1) and negatives
                if (typeof raw === 'number' || (typeof raw === 'string' && raw.trim() !== '')) {
                    const v = Number(raw);
                    if (Number.isFinite(v) && v >= 0) return v;
                }
                // Fall back to the default, expressed in the saved unit
                return unitPreference === 'large' ? defaults.thresholds[key] / 1000 : defaults.thresholds[key];
            };
            return {
                ...parsed,
                unitPreference,
                thresholds: { energy_draw: pick('energy_draw'), carbon_emissions: pick('carbon_emissions') },
            };
        } catch (e) {
            console.error("Failed to parse settings", e);
            return defaults;
        }
    };

    const [settings, setSettings] = useState(loadSettings);

    // Persist on change
    useEffect(() => {
        try {
            localStorage.setItem('ecoshift_settings', JSON.stringify(settings));
        } catch (e) {
            // Storage full or unavailable: settings still work for this session
            console.warn("Could not save settings", e);
        }
    }, [settings]);

    const updateSettings = (newSettings) => {
        setSettings(prev => ({ ...prev, ...newSettings }));
    };

    return (
        <SettingsContext.Provider value={{ settings, updateSettings }}>
            {children}
        </SettingsContext.Provider>
    );
}
