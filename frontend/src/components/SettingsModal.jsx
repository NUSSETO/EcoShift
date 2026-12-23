import { useEffect, useRef, useState } from 'react';
import { useSettings } from '../context/useSettings';
import { X } from 'lucide-react';

export default function SettingsModal({ isOpen, onClose }) {
    const { settings, updateSettings } = useSettings();
    const closeBtnRef = useRef(null);
    // Holds raw in-progress input strings while editing so clearing or typing
    // decimals (e.g. "0.06") works smoothly without snapping immediately to 0.
    const [draftThresholds, setDraftThresholds] = useState({});

    // Close on Escape and manage focus while open
    useEffect(() => {
        if (!isOpen) return undefined;
        const previousFocus = document.activeElement;
        closeBtnRef.current?.focus();
        const onKey = (e) => {
            if (e.key === 'Escape') {
                setDraftThresholds({});
                onClose();
            }
        };
        window.addEventListener('keydown', onKey);
        return () => {
            window.removeEventListener('keydown', onKey);
            if (previousFocus && typeof previousFocus.focus === 'function') {
                previousFocus.focus();
            }
        };
    }, [isOpen, onClose]);

    if (!isOpen) return null;

    const isLarge = settings.unitPreference === 'large';

    const handleClose = () => {
        setDraftThresholds({});
        onClose();
    };

    const handleUnitChange = (e) => {
        const newUnit = e.target.value;
        const currentUnit = settings.unitPreference;
        
        if (newUnit !== currentUnit) {
            const multiplier = newUnit === 'large' ? 0.001 : 1000;
            const nextEnergy = Number((settings.thresholds.energy_draw * multiplier).toFixed(6));
            const nextCarbon = Number((settings.thresholds.carbon_emissions * multiplier).toFixed(6));

            setDraftThresholds({});
            updateSettings({ 
                unitPreference: newUnit,
                thresholds: {
                    energy_draw: nextEnergy,
                    carbon_emissions: nextCarbon
                }
            });
        }
    };

    const handleThresholdChange = (metric, rawValue) => {
        setDraftThresholds(prev => ({ ...prev, [metric]: rawValue }));
        if (rawValue.trim() === '') return;
        const parsed = Number(rawValue);
        if (Number.isFinite(parsed) && parsed >= 0) {
            updateSettings({
                thresholds: {
                    ...settings.thresholds,
                    [metric]: parsed
                }
            });
        }
    };

    const handleThresholdBlur = (metric) => {
        setDraftThresholds(prev => {
            const next = { ...prev };
            delete next[metric];
            return next;
        });
    };

    const energyInputValue = draftThresholds.energy_draw ?? String(settings.thresholds.energy_draw);
    const carbonInputValue = draftThresholds.carbon_emissions ?? String(settings.thresholds.carbon_emissions);

    return (
        <div className="settings-modal-overlay" onClick={handleClose}>
            <div
                className="settings-modal-content"
                role="dialog"
                aria-modal="true"
                aria-labelledby="settings-modal-title"
                onClick={e => e.stopPropagation()}
            >
                <div className="settings-modal-header">
                    <h2 id="settings-modal-title">Dashboard Settings</h2>
                    <button
                        ref={closeBtnRef}
                        type="button"
                        className="close-btn"
                        onClick={handleClose}
                        aria-label="Close settings"
                    >
                        <X size={24} aria-hidden="true" />
                    </button>
                </div>

                <div className="settings-section">
                    <h3 id="unit-pref-heading">Unit Preference</h3>
                    <p className="settings-desc">Choose the scale for displaying energy and emission values.</p>
                    <div className="radio-group" role="radiogroup" aria-labelledby="unit-pref-heading">
                        <label>
                            <input
                                type="radio"
                                name="unit"
                                value="standard"
                                checked={settings.unitPreference === 'standard'}
                                onChange={handleUnitChange}
                            />
                            Standard (kWh, kgCO₂)
                        </label>
                        <label>
                            <input
                                type="radio"
                                name="unit"
                                value="large"
                                checked={settings.unitPreference === 'large'}
                                onChange={handleUnitChange}
                            />
                            Large (MWh, Tonnes CO₂)
                        </label>
                    </div>
                </div>

                <div className="settings-section">
                    <h3>Alert Thresholds</h3>
                    <p className="settings-desc">Set non-negative limits for alerts, chart threshold lines, and alert reports.</p>
                    
                    <div className="input-group">
                        <label htmlFor="threshold-energy">Energy Draw ({isLarge ? 'MWh' : 'kWh'})</label>
                        <input
                            id="threshold-energy"
                            type="number"
                            min="0"
                            step={isLarge ? '0.001' : '1'}
                            value={energyInputValue}
                            onChange={(e) => handleThresholdChange('energy_draw', e.target.value)}
                            onBlur={() => handleThresholdBlur('energy_draw')}
                        />
                    </div>
                    
                    <div className="input-group">
                        <label htmlFor="threshold-carbon">Carbon Emissions ({isLarge ? 'Tonnes CO₂' : 'kgCO₂'})</label>
                        <input
                            id="threshold-carbon"
                            type="number"
                            min="0"
                            step={isLarge ? '0.001' : '1'}
                            value={carbonInputValue}
                            onChange={(e) => handleThresholdChange('carbon_emissions', e.target.value)}
                            onBlur={() => handleThresholdBlur('carbon_emissions')}
                        />
                    </div>
                </div>
            </div>
        </div>
    );
}
