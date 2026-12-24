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
          <p>頁面無法顯示。</p>
          <button type="button" className="look-button is-primary" onClick={() => window.location.reload()}>重新載入</button>
        </div>
      );
    }
    return this.props.children;
  }
}

export default ErrorBoundary;
