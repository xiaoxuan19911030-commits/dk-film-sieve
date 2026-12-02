import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { errorMessage } from '../api/client';
import { statsApi } from '../api/stats';
import { useAuth } from '../context/AuthContext';
import type { HealthInfo } from '../types/api';
import { IconFilm, IconRefresh, IconSpinner, IconWarning } from './Icons';

export function LoginPage() {
  const { login, connectionError } = useAuth();
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    inputRef.current?.focus();
    const controller = new AbortController();
    statsApi
      .health(controller.signal)
      .then((info) => {
        setHealth(info);
        setHealthError(null);
      })
      .catch((err: unknown) => {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setHealthError(errorMessage(err, '无法连接后端服务'));
      });
    return () => controller.abort();
  }, []);

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    if (!password) {
      setError('请输入访问密码');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await login(password);
      setPassword('');
    } catch (err) {
      setError(errorMessage(err, '登录失败，请稍后重试'));
    } finally {
      setSubmitting(false);
    }
  };

  const connectionIssue = healthError ?? connectionError;

  return (
    <div className="login-page">
      <div className="login-glow" aria-hidden="true" />
      <div className="login-card">
        <div className="login-brand">
          <span className="login-brand__mark">
            <IconFilm size={26} />
          </span>
          <div>
            <h1>DK 影片快筛</h1>
            <p>快速筛选你的媒体库</p>
          </div>
        </div>

        <form className="login-form" onSubmit={handleSubmit} noValidate>
          <label className="field-label" htmlFor="login-password">
            访问密码
          </label>
          <div className="password-field">
            <input
              ref={inputRef}
              id="login-password"
              className="text-input"
              type={showPassword ? 'text' : 'password'}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="请输入访问密码"
              autoComplete="current-password"
              disabled={submitting}
              maxLength={200}
            />
            <button
              type="button"
              className="password-toggle"
              onClick={() => setShowPassword((visible) => !visible)}
              aria-label={showPassword ? '隐藏密码' : '显示密码'}
              tabIndex={-1}
            >
              {showPassword ? '隐藏' : '显示'}
            </button>
          </div>

          {error ? (
            <div className="login-error" role="alert">
              <IconWarning size={16} />
              <span>{error}</span>
            </div>
          ) : null}

          <button type="submit" className="btn btn--primary login-submit" disabled={submitting}>
            {submitting ? <IconSpinner size={16} /> : null}
            {submitting ? '正在登录…' : '登录'}
          </button>
        </form>

        <div className="login-status">
          {connectionIssue ? (
            <span className="login-status__item login-status__item--warn">
              <IconWarning size={14} />
              {connectionIssue}
            </span>
          ) : health ? (
            <span className="login-status__item">
              <span className="status-dot status-dot--ok" />
              服务在线 · v{health.version}
              {!health.ffmpeg ? (
                <span className="login-status__warn"> · FFmpeg 不可用</span>
              ) : null}
            </span>
          ) : (
            <span className="login-status__item">
              <span className="status-dot status-dot--pending" />
              正在连接服务…
            </span>
          )}
          {connectionIssue ? (
            <button
              type="button"
              className="icon-btn"
              onClick={() => window.location.reload()}
              aria-label="重新连接"
              title="重新连接"
            >
              <IconRefresh size={15} />
            </button>
          ) : null}
        </div>
      </div>
      <p className="login-footer">密码仅用于本次登录，不会保存在浏览器中</p>
    </div>
  );
}
