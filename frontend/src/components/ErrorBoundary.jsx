import { Component } from "react";

/** Keeps one broken panel from taking the whole dashboard down.
 *
 * A throw during render unmounts the entire React tree, so a single bad figure
 * used to leave a blank page with the data still sitting there on the server.
 * That happened for real: the frontend was rebuilt while the Python process
 * still served an older response shape, and reading a missing field off a chart
 * point blanked everything. Same instinct as Promise.allSettled in the loader —
 * one failure should cost you one thing, not all of them.
 */
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    // Left in deliberately: this is the only trace of a crash that the browser
    // console keeps after the panel is replaced.
    console.error("Panel crashed:", error, info);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="panel">
        <div className="empty-state">
          <p>This tab couldn't be drawn.</p>
          <p className="hint">
            Your data is fine — nothing here changes it. This usually means the
            dashboard was rebuilt while an older server was still running: restart
            it with <code>HOST=127.0.0.1 ./run.sh</code> and reload. The details are
            in the browser console.
          </p>
          <p className="hint">
            <code>{String(this.state.error?.message ?? this.state.error)}</code>
          </p>
        </div>
      </div>
    );
  }
}
