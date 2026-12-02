import { useCallback, useEffect, useState } from 'react';
import { errorMessage } from '../../api/client';
import { scanApi } from '../../api/scan';
import { useStats } from '../../context/StatsContext';
import { useToast } from '../../context/ToastContext';
import { formatDateTime } from '../../lib/format';
import type { AppSettings, ScanStatus, SettingsPatch } from '../../types/api';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { Spinner } from '../common/Spinner';
import { IconRefresh, IconScan } from '../Icons';
import { SettingsCard } from './SettingsCard';

interface ScanSectionProps {
  settings: AppSettings;
  onUpdate: (patch: SettingsPatch, options?: { debounceMs?: number; key?: string }) => void;
}

const PHASE_LABELS: Record<string, string> = {
  idle: '空闲',
  scanning: '扫描文件中',
  queued: '排队中',
  running: '扫描中',
  finished: '已完成',
  interrupted: '已中断',
  failed: '失败',
};

function phaseLabel(phase: string | null | undefined): string {
  if (!phase) return '空闲';
  return PHASE_LABELS[phase] ?? phase;
}

export function ScanSection({ settings, onUpdate }: ScanSectionProps) {
  const toast = useToast();
  const { refresh: refreshStats } = useStats();
  const [status, setStatus] = useState<ScanStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [confirmFull, setConfirmFull] = useState(false);
  const [intervalInput, setIntervalInput] = useState(String(settings.scan_interval_minutes));

  useEffect(() => {
    setIntervalInput(String(settings.scan_interval_minutes));
  }, [settings.scan_interval_minutes]);

  const loadStatus = useCallback(async () => {
    try {
      const next = await scanApi.status();
      setStatus(next);
      setError(null);
    } catch (err) {
      setError(errorMessage(err, '读取扫描状态失败'));
    }
  }, []);

  useEffect(() => {
    void loadStatus();
    const timer = window.setInterval(() => void loadStatus(), status?.running ? 1500 : 5000);
    return () => window.clearInterval(timer);
  }, [loadStatus, status?.running]);

  const startScan = async (mode: 'incremental' | 'full') => {
    if (starting) return;
    setStarting(true);
    try {
      const response = await scanApi.start(mode);
      if (response.status === 'already_running') {
        toast.info('已有扫描正在运行，请稍候');
      } else {
        toast.success(mode === 'full' ? '完整扫描已开始' : '增量扫描已开始');
      }
      await loadStatus();
      refreshStats();
    } catch (err) {
      toast.error(`启动扫描失败：${errorMessage(err)}`);
    } finally {
      setStarting(false);
      setConfirmFull(false);
    }
  };

  const running = status?.running ?? false;

  return (
    <SettingsCard
      title="扫描"
      description="扫描媒体目录以导入新影片、更新文件变化。同一时间只会运行一个扫描任务。"
      icon={<IconScan size={18} />}
      actions={
        <button
          type="button"
          className="icon-btn"
          onClick={() => void loadStatus()}
          aria-label="刷新扫描状态"
          title="刷新扫描状态"
        >
          <IconRefresh size={16} />
        </button>
      }
    >
      <div className={`scan-status${running ? ' is-running' : ''}`}>
        <div className="scan-status__head">
          <span className={`badge tone ${running ? 'tone--info' : 'tone--muted'}`}>
            {running ? (
              <>
                <Spinner size={11} /> 扫描中
              </>
            ) : (
              '空闲'
            )}
          </span>
          <span className="scan-status__phase">{phaseLabel(status?.phase)}</span>
          {status?.mode ? (
            <span className="muted">{status.mode === 'full' ? '完整扫描' : '增量扫描'}</span>
          ) : null}
          {status?.job_id ? <span className="muted">任务 #{status.job_id}</span> : null}
        </div>
        <div className="scan-stats">
          <span>
            <b>{status?.scanned ?? 0}</b> 已扫描
          </span>
          <span>
            <b>{status?.added ?? 0}</b> 新增
          </span>
          <span>
            <b>{status?.updated ?? 0}</b> 更新
          </span>
          <span>
            <b>{status?.missing ?? 0}</b> 缺失
          </span>
        </div>
        {status?.current_path ? (
          <p className="scan-current" title={status.current_path}>
            {status.current_path}
          </p>
        ) : null}
        {status?.error ? <p className="inline-error">{status.error}</p> : null}
        <p className="muted scan-times">
          开始于 {formatDateTime(status?.started_at)} · 结束于 {formatDateTime(status?.finished_at)} ·
          下次自动扫描 {formatDateTime(status?.next_scan_at)}
        </p>
      </div>

      {error ? <p className="inline-error">{error}</p> : null}

      <div className="scan-actions">
        <button
          type="button"
          className="btn btn--primary"
          onClick={() => void startScan('incremental')}
          disabled={starting || running}
        >
          {starting ? <Spinner size={14} /> : <IconScan size={15} />}
          立即扫描
        </button>
        <button
          type="button"
          className="btn btn--ghost"
          onClick={() => setConfirmFull(true)}
          disabled={starting || running}
        >
          完整扫描
        </button>
        <span className="muted">完整扫描会重新检查所有文件，耗时更长；日常建议使用立即扫描。</span>
      </div>

      <div className="settings-subsection">
        <h4>自动扫描</h4>
        <div className="setting-row">
          <div className="setting-row__label">
            <span>启用自动扫描</span>
            <p className="field-hint">按固定间隔在后台自动运行增量扫描。</p>
          </div>
          <label className="switch">
            <input
              type="checkbox"
              checked={settings.auto_scan_enabled}
              onChange={(event) =>
                onUpdate({ auto_scan_enabled: event.target.checked }, { debounceMs: 150 })
              }
            />
            <span className="switch__track" aria-hidden="true" />
          </label>
        </div>
        <div className="setting-row">
          <div className="setting-row__label">
            <span>扫描间隔（分钟）</span>
            <p className="field-hint">范围 1–1440 分钟。</p>
          </div>
          <div className="setting-row__control">
            <input
              type="number"
              className="number-input"
              min={1}
              max={1440}
              step={1}
              value={intervalInput}
              onChange={(event) => {
                const raw = event.target.value;
                setIntervalInput(raw);
                const parsed = Number(raw);
                if (Number.isInteger(parsed) && parsed >= 1 && parsed <= 1440) {
                  onUpdate(
                    { scan_interval_minutes: parsed },
                    { key: 'scan_interval_minutes', debounceMs: 600 },
                  );
                }
              }}
              aria-label="自动扫描间隔分钟"
            />
          </div>
        </div>
        <div className="setting-row">
          <div className="setting-row__label">
            <span>容器启动时自动扫描</span>
            <p className="field-hint">Docker 容器启动后自动运行一次增量扫描。</p>
          </div>
          <label className="switch">
            <input
              type="checkbox"
              checked={settings.scan_on_startup}
              onChange={(event) =>
                onUpdate({ scan_on_startup: event.target.checked }, { debounceMs: 150 })
              }
            />
            <span className="switch__track" aria-hidden="true" />
          </label>
        </div>
      </div>

      <ConfirmDialog
        open={confirmFull}
        title="开始完整扫描"
        busy={starting}
        confirmLabel="开始完整扫描"
        onCancel={() => setConfirmFull(false)}
        onConfirm={() => void startScan('full')}
        warning="完整扫描会重新检查媒体目录中的所有文件，可能持续较长时间。"
      >
        <p>确定要立即开始完整扫描吗？</p>
      </ConfirmDialog>
    </SettingsCard>
  );
}
