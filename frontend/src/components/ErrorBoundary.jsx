import React from 'react';
import '../index.css';

class ErrorBoundary extends React.Component {
  state = { hasError: false };

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  componentDidCatch(error, info) {
    console.error('EcoShift error:', error, info);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="page-message" role="alert">
          <p>The page failed to load.</p>
          <button type="button" onClick={() => window.location.reload()}>Reload</button>
        </div>
      );
    }
    return this.props.children;
  }
}

export default ErrorBoundary;
