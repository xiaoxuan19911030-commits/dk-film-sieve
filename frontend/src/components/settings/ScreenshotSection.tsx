import type { AppSettings, SettingsPatch } from '../../types/api';
import { IconImage } from '../Icons';
import { SettingsCard } from './SettingsCard';

interface ScreenshotSectionProps {
  settings: AppSettings;
  onUpdate: (patch: SettingsPatch, options?: { debounceMs?: number; key?: string }) => void;
}

function SliderField({
  label,
  value,
  min,
  max,
  step,
  suffix,
  hint,
  onChange,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step: number;
  suffix: string;
  hint?: string;
  onChange: (value: number) => void;
}) {
  return (
    <div className="slider-field">
      <div className="slider-field__head">
        <span className="slider-field__label">{label}</span>
        <output className="slider-field__value">
          {value}
          <span className="slider-field__suffix">{suffix}</span>
        </output>
      </div>
      <input
        type="range"
        className="range-input"
        min={min}
        max={max}
        step={step}
        value={Math.min(max, Math.max(min, value))}
        onChange={(event) => onChange(Number(event.target.value))}
        aria-label={label}
      />
      <div className="slider-field__bounds">
        <span>
          {min}
          {suffix}
        </span>
        <span>
          {max}
          {suffix}
        </span>
      </div>
      {hint ? <p className="field-hint">{hint}</p> : null}
    </div>
  );
}

export function ScreenshotSection({ settings, onUpdate }: ScreenshotSectionProps) {
  const hw = settings.hardware;
  const maxConcurrency = Math.max(1, hw?.max_concurrency ?? 6);
  const recommendedConcurrency = Math.max(
    1,
    Math.min(maxConcurrency, hw?.recommended_concurrency ?? 2),
  );
  const webpSupported = hw?.webp_supported ?? true;

  const hardwareDesc = hw
    ? `检测到 ${hw.effective_cpus} 核 CPU${
        hw.memory_gb !== null ? ` / ${hw.memory_gb} GB 内存` : ''
      }${hw.gpu_hint ? ` / GPU(${hw.gpu_hint})` : ''}，并发上限 ${maxConcurrency}，建议 ${recommendedConcurrency} 个。`
    : '同时运行的截图 worker 数，保存后即时生效。';

  return (
    <SettingsCard
      title="显示与截图"
      description="展示墙大小控制排版；新截图按原片分辨率生成并保存为 WebP。修改参数不影响已生成的旧截图。"
      icon={<IconImage size={18} />}
    >
      <div className="screenshot-policy-banner">
        <span className="badge tone tone--ok">原片原始分辨率</span>
        <span className="badge tone tone--info">
          {webpSupported ? 'WebP 高效压缩' : 'JPEG 兼容输出'}
        </span>
        <span className="muted">
          已取消宽度限制；旧版 JPEG 缓存直接复用展示，改设置不会触发全盘重截。
        </span>
      </div>

      <div className="setting-row">
        <div className="setting-row__label">
          <span>后台自动生成截图</span>
          <p className="field-hint">
            关闭/暂停时不会在后台生成新截图，也不会触发定时扫描；适合先添加目录或调整截图缓存保存位置后再开始。
          </p>
        </div>
        <div className="setting-row__control">
          <input
            type="checkbox"
            className="switch"
            checked={!settings.screenshots_paused}
            onChange={(event) => onUpdate({ screenshots_paused: !event.target.checked })}
            aria-label="后台自动生成截图"
          />
        </div>
      </div>

      <div className="settings-columns">
        <SliderField
          label="展示墙图片大小"
          value={settings.display_size}
          min={160}
          max={720}
          step={10}
          suffix="px"
          hint="控制筛选页一屏能显示多少张图（也可在筛选页顶部直接调节）；只改变排版，不碰截图文件。"
          onChange={(value) =>
            onUpdate({ display_size: value }, { key: 'display_size', debounceMs: 350 })
          }
        />
        <SliderField
          label="以后新影片截图数量"
          value={settings.screenshot_count}
          min={3}
          max={50}
          step={1}
          suffix=" 张"
          hint="支持 3～50 张；只影响之后新生成或补齐截图的影片，已有截图保持原样。"
          onChange={(value) =>
            onUpdate({ screenshot_count: value }, { key: 'screenshot_count', debounceMs: 600 })
          }
        />
        <SliderField
          label="以后新影片截图质量"
          value={settings.screenshot_quality}
          min={1}
          max={10}
          step={1}
          suffix=" / 10"
          hint="影响 WebP 压缩清晰度（推荐 7～9）；只影响之后新生成的截图。"
          onChange={(value) =>
            onUpdate({ screenshot_quality: value }, { key: 'screenshot_quality', debounceMs: 600 })
          }
        />
        <SliderField
          label="截图并发数"
          value={Math.min(maxConcurrency, settings.screenshot_concurrency)}
          min={1}
          max={maxConcurrency}
          step={1}
          suffix=" 个"
          hint={hardwareDesc}
          onChange={(value) =>
            onUpdate(
              { screenshot_concurrency: value },
              { key: 'screenshot_concurrency', debounceMs: 600 },
            )
          }
        />
        <SliderField
          label="预加载数量"
          value={settings.prefetch_count}
          min={1}
          max={12}
          step={1}
          suffix=" 部"
          hint="筛选时提前预加载后续影片的截图数量。"
          onChange={(value) =>
            onUpdate({ prefetch_count: value }, { key: 'prefetch_count', debounceMs: 600 })
          }
        />
      </div>
    </SettingsCard>
  );
}
