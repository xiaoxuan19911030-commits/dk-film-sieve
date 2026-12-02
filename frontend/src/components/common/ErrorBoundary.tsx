import { Component } from 'react';
import type { ErrorInfo, ReactNode } from 'react';

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  error: Error | null;
}

/** 顶层错误边界：任何渲染异常都不允许出现白屏。 */
export class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  state: ErrorBoundaryState = { error: null };

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('[DK影片快筛] 渲染异常', error, info.componentStack);
  }

  private handleReload = (): void => {
    window.location.reload();
  };

  render(): ReactNode {
    const { error } = this.state;
    if (error) {
      return (
        <div className="fatal-screen" role="alert">
          <div className="fatal-card">
            <h1>页面出错了</h1>
            <p>界面遇到一个未处理的错误。你可以刷新页面重试，已有分类数据保存在服务端。</p>
            <pre className="fatal-detail">{error.message}</pre>
            <button type="button" className="btn btn--primary" onClick={this.handleReload}>
              刷新页面
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
