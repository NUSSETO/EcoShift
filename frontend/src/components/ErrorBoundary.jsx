import React from 'react';
import '../index.css';

class ErrorBoundary extends React.Component {
  state = { hasError: false, error: null };
  
  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }
  
  componentDidCatch(error, info) {
    console.error('EcoShift Error Boundary caught an uncaught exception:', error, info);
  }
  
  render() {
    if (this.state.hasError) {
      return (
        <div className="error-screen" style={{ textAlign: 'center', padding: '2rem' }}>
          <h2 style={{ fontSize: '2rem', marginBottom: '1rem', color: '#ff3366' }}>⚡ Something went wrong</h2>
          <p style={{ color: '#8b949e', marginBottom: '1.5rem', maxWidth: '500px' }}>
            EcoShift encountered an unexpected error. This has been logged, but you may need to reload the application.
          </p>
          {this.state.error && (
            <pre style={{
              background: 'rgba(0, 0, 0, 0.3)',
              border: '1px solid rgba(255, 255, 255, 0.08)',
              padding: '1rem',
              borderRadius: '8px',
              color: '#ff3366',
              maxWidth: '600px',
              overflowX: 'auto',
              marginBottom: '2rem',
              textAlign: 'left',
              fontFamily: 'monospace',
              fontSize: '0.85rem'
            }}>
              {this.state.error.toString()}
            </pre>
          )}
          <button 
            onClick={() => window.location.reload()}
            style={{
              background: 'linear-gradient(90deg, #ff3366, #ff6b6b)',
              border: 'none',
              color: '#fff',
              padding: '0.75rem 1.5rem',
              borderRadius: '8px',
              fontSize: '1rem',
              fontWeight: '600',
              cursor: 'pointer',
              boxShadow: '0 4px 14px rgba(255, 51, 102, 0.4)'
            }}
          >
            Reload EcoShift
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}

export default ErrorBoundary;
