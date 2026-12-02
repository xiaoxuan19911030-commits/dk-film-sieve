import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { errorMessage } from '../../api/client';
import { directoriesApi } from '../../api/directories';
import { useAuth } from '../../context/AuthContext';
import { useToast } from '../../context/ToastContext';
import { folderBasename, hasNativeFolderPicker, pickNativeFolders } from '../../lib/desktop';
import type { AppSettings, DirectoryItem, SettingsPatch } from '../../types/api';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { EmptyState } from '../common/EmptyState';
import { ErrorState } from '../common/ErrorState';
import { Spinner } from '../common/Spinner';
import {
  IconClose,
  IconCopy,
  IconFolder,
  IconInfo,
  IconPlus,
  IconRefresh,
  IconShield,
  IconTrash,
} from '../Icons';
import { DirectoryBrowserModal, type PickedDirectoryInput } from './DirectoryBrowserModal';
import { SettingsCard } from './SettingsCard';

interface DirectoriesSectionProps {
  settings: AppSettings;
  onUpdateSettings: (patch: SettingsPatch, options?: { debounceMs?: number; key?: string }) => void;
  onChanged: () => void;
}

export function DirectoriesSection({
  settings,
  onUpdateSettings,
  onChanged,
}: DirectoriesSectionProps) {
  const { desktopMode } = useAuth();
  const toast = useToast();
  const [items, setItems] = useState<DirectoryItem[]>([]);
  const [mediaRoot, setMediaRoot] = useState('/media');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showManualAdd, setShowManualAdd] = useState(false);
  const [addPath, setAddPath] = useState('');
  const [addName, setAddName] = useState('');
  const [addError, setAddError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [editPath, setEditPath] = useState('');
  const [editName, setEditName] = useState('');
  const [editError, setEditError] = useState<string | null>(null);
  const [savingEdit, setSavingEdit] = useState<number | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DirectoryItem | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [browserOpen, setBrowserOpen] = useState(false);
  const [excludeTarget, setExcludeTarget] = useState<DirectoryItem | null>(null);
  const [excludeBusy, setExcludeBusy] = useState(false);
  const [globalExcludeInput, setGlobalExcludeInput] = useState('');
  const [guideTab, setGuideTab] = useState<'none' | 'desktop' | 'nas' | 'troubleshoot'>('none');
  const [nasHostPath, setNasHostPath] = useState('/vol1/1000/影视');
  const [nasReadOnly, setNasReadOnly] = useState(false);
  const [nasUseUid, setNasUseUid] = useState(false);
  const wizardInitRef = useRef(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const response = await directoriesApi.list();
      setItems(response.items);
      setMediaRoot(response.media_root);
      setError(null);
      if (!wizardInitRef.current) {
        wizardInitRef.current = true;
        if (!desktopMode && response.items.length === 0) {
          setGuideTab('desktop');
        }
      }
    } catch (err) {
      setError(errorMessage(err, '读取媒体目录失败'));
    } finally {
      setLoading(false);
    }
  }, [desktopMode]);

  useEffect(() => {
    void load();
  }, [load]);

  const normSlash = (value: string): string => value.replace(/\\/g, '/').replace(/\/+$/, '');

  const isUnderMediaRoot = (value: string): boolean => {
    if (desktopMode) {
      return /^([A-Za-z]:[/\\]|\/)/.test(value.trim());
    }
    const root = normSlash(mediaRoot);
    const target = normSlash(value);
    if (!root || !target) return false;
    return target === root || target.startsWith(`${root}/`);
  };

  const createDirectory = async (path: string, name?: string) => {
    setAdding(true);
    setAddError(null);
    try {
      await directoriesApi.create({ path, name: name?.trim() || undefined });
      setAddPath('');
      setAddName('');
      const fallbackName = normSlash(path).split('/').pop() || path;
      toast.success(`已添加媒体目录「${name?.trim() || fallbackName}」`);
      setBrowserOpen(false);
      await load();
      onChanged();
    } catch (err) {
      const msg = errorMessage(err, '添加目录失败');
      setAddError(msg);
      toast.error(msg);
    } finally {
      setAdding(false);
    }
  };

  const createDirectoriesBatch = async (
    picked: PickedDirectoryInput[],
    autoScan: boolean,
  ) => {
    if (picked.length === 0) return;
    setAdding(true);
    setAddError(null);
    try {
      const resp = await directoriesApi.createBatch(picked, autoScan);
      const createdCount = resp.created.length;
      const skippedCount = resp.skipped.length;
      if (createdCount > 0) {
        const skipNote = skippedCount > 0 ? `（跳过 ${skippedCount} 个重复或重叠项）` : '';
        if (resp.scan_started) {
          toast.success(`已一键添加 ${createdCount} 个目录，已启动自动扫描${skipNote}`);
        } else {
          toast.success(
            `已添加 ${createdCount} 个目录${skipNote}；可继续添加目录或修改设置，完成后到「未分类」首页点击「开始」即可扫描并截图`,
          );
        }
        setBrowserOpen(false);
        await load();
        onChanged();
      } else {
        const reason = resp.skipped[0]?.reason || '没有可添加的新目录';
        toast.info(reason);
      }
    } catch (err) {
      const msg = errorMessage(err, '批量添加目录失败');
      setAddError(msg);
      toast.error(msg);
    } finally {
      setAdding(false);
    }
  };

  const copySnippet = async (text: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`已复制${label}`);
    } catch {
      toast.info('当前环境不支持自动剪贴板，请手动全选复制下方配置');
    }
  };

  const handleNativePick = async () => {
    if (adding) return;
    if (!hasNativeFolderPicker()) {
      setBrowserOpen(true);
      return;
    }
    try {
      const paths = await pickNativeFolders();
      if (paths.length === 0) return;
      const picked: PickedDirectoryInput[] = paths.map((p) => ({
        path: p,
        name: folderBasename(p),
      }));
      await createDirectoriesBatch(picked, false);
    } catch (err) {
      toast.error(errorMessage(err, '打开系统文件夹选择窗口失败'));
    }
  };

  const handleManualAdd = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (adding) return;
    const path = addPath.trim().replace(/[\\/]+$/, '');
    if (!path) {
      setAddError(desktopMode ? '请输入本地文件夹路径' : '请输入容器内目录路径');
      return;
    }
    if (!isUnderMediaRoot(path)) {
      setAddError(
        desktopMode
          ? '请输入本地文件夹绝对路径，例如 D:/Movies'
          : `目录路径必须位于容器媒体根目录 ${mediaRoot} 下，例如 ${normSlash(mediaRoot)}/电影`,
      );
      return;
    }
    await createDirectory(path, addName);
  };

  const beginEdit = (item: DirectoryItem) => {
    setEditingId(item.id);
    setEditPath(item.path);
    setEditName(item.name);
    setEditError(null);
  };

  const cancelEdit = () => {
    setEditingId(null);
    setEditError(null);
  };

  const saveEdit = async (item: DirectoryItem) => {
    if (savingEdit !== null) return;
    const path = editPath.trim().replace(/[\\/]+$/, '');
    const name = editName.trim();
    if (!path && !name) {
      setEditError('目录路径和名称至少填写一项');
      return;
    }
    if (path && !isUnderMediaRoot(path)) {
      setEditError(`目录路径必须位于容器媒体根目录 ${mediaRoot} 下`);
      return;
    }
    setSavingEdit(item.id);
    setEditError(null);
    try {
      const payload: { path?: string; name?: string } = {};
      if (path && path !== item.path) payload.path = path;
      if (name && name !== item.name) payload.name = name;
      if (Object.keys(payload).length === 0) {
        setEditingId(null);
        return;
      }
      await directoriesApi.update(item.id, payload);
      toast.success('目录已更新');
      setEditingId(null);
      await load();
      onChanged();
    } catch (err) {
      setEditError(errorMessage(err, '更新目录失败'));
    } finally {
      setSavingEdit(null);
    }
  };

  const saveDirectoryExcludes = async (excludePaths: string[]) => {
    if (!excludeTarget || excludeBusy) return;
    setExcludeBusy(true);
    try {
      await directoriesApi.update(excludeTarget.id, { exclude_paths: excludePaths });
      toast.success(`已更新「${excludeTarget.name}」的排除子目录（下次扫描生效）`);
      setExcludeTarget(null);
      await load();
      onChanged();
    } catch (err) {
      toast.error(errorMessage(err, '保存排除规则失败'));
    } finally {
      setExcludeBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget || deleteBusy) return;
    setDeleteBusy(true);
    setDeleteError(null);
    try {
      const response = await directoriesApi.remove(deleteTarget.id);
      toast.success(
        `目录已移除，${response.removed_movies} 部相关影片已隐藏（源文件未删除）`,
      );
      setDeleteTarget(null);
      await load();
      onChanged();
    } catch (err) {
      setDeleteError(errorMessage(err, '移除目录失败'));
    } finally {
      setDeleteBusy(false);
    }
  };

  const globalExcludes = settings.exclude_dir_names ?? [];

  const addGlobalExclude = () => {
    const cleaned = globalExcludeInput.trim().replace(/[/\\]/g, '');
    if (!cleaned) return;
    if (globalExcludes.some((item) => item.toLowerCase() === cleaned.toLowerCase())) {
      setGlobalExcludeInput('');
      return;
    }
    onUpdateSettings(
      { exclude_dir_names: [...globalExcludes, cleaned] },
      { key: 'exclude_dir_names', debounceMs: 150 },
    );
    setGlobalExcludeInput('');
  };

  const removeGlobalExclude = (name: string) => {
    onUpdateSettings(
      { exclude_dir_names: globalExcludes.filter((item) => item !== name) },
      { key: 'exclude_dir_names', debounceMs: 150 },
    );
  };

  return (
    <SettingsCard
      title="媒体目录与排除规则"
      description={
        desktopMode ? (
          <>直接选择本机任意磁盘或文件夹进行扫描筛选；不想扫描某个子文件夹可点「排除子目录」。</>
        ) : (
          <>
            推荐挂载宿主机总父目录到容器 <code className="inline-code">{mediaRoot}</code> 下，点「浏览并添加目录」直接按真实文件夹名添加。
          </>
        )
      }
      icon={<IconFolder size={18} />}
      actions={
        <div className="directory-header-actions">
          {desktopMode ? (
            <button
              type="button"
              className="btn btn--primary btn--sm"
              onClick={() => void handleNativePick()}
              disabled={adding}
            >
              <IconPlus size={14} />
              选择本地文件夹
            </button>
          ) : (
            <>
              <button
                type="button"
                className="btn btn--primary btn--sm"
                onClick={() => setBrowserOpen(true)}
                disabled={adding}
              >
                <IconPlus size={14} />
                浏览并添加目录
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setShowManualAdd((prev) => !prev)}
              >
                {showManualAdd ? '收起手动输入' : '手动路径'}
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setGuideTab((prev) => (prev === 'none' ? 'desktop' : 'none'))}
                title="打开桌面端一键脚本与 NAS 一次挂载授权向导"
              >
                <IconInfo size={14} />
                一键授权向导
              </button>
            </>
          )}
          <button type="button" className="icon-btn" onClick={() => void load()} aria-label="刷新目录列表">
            {loading ? <Spinner size={16} /> : <IconRefresh size={16} />}
          </button>
        </div>
      }
    >
      {settings.screenshots_paused ? (
        <div className="notice notice--info" role="status">
          <IconInfo size={16} />
          <span>
            当前后台扫描与截图已暂停：你可以先连续添加多个文件夹、设置排除子目录或改好「缓存与存储」保存盘符；全部设置完成后回到「未分类」首页点击「开始」即可启动。
          </span>
        </div>
      ) : null}

      {!desktopMode && guideTab !== 'none' ? (() => {
        const cleanHost = (nasHostPath.trim() || '/vol1/1000/影视').replace(/\/+$/, '');
        const nasVolumeLine = `- "${cleanHost}:/media${nasReadOnly ? ':ro' : ''}"`;
        const puidBlock = nasUseUid ? 'environment:\n  - PUID=1000\n  - PGID=1000\n' : '';
        const nasComposeSnippet = `${puidBlock}volumes:\n  - "./data:/data"\n  ${nasVolumeLine}`;
        const unixCmd = './scripts/setup-desktop.sh';
        return (
          <div className="deploy-guide">
            <div className="deploy-guide__tabs">
              <button
                type="button"
                className={`btn btn--sm ${guideTab === 'desktop' ? 'btn--primary' : 'btn--ghost'}`}
                onClick={() => setGuideTab('desktop')}
              >
                桌面 Docker 一键脚本
              </button>
              <button
                type="button"
                className={`btn btn--sm ${guideTab === 'nas' ? 'btn--primary' : 'btn--ghost'}`}
                onClick={() => setGuideTab('nas')}
              >
                NAS 一次挂载生成器
              </button>
              <button
                type="button"
                className={`btn btn--sm ${guideTab === 'troubleshoot' ? 'btn--primary' : 'btn--ghost'}`}
                onClick={() => setGuideTab('troubleshoot')}
              >
                只读 / 无权限排查
              </button>
              <button
                type="button"
                className="icon-btn icon-btn--sm"
                style={{ marginLeft: 'auto' }}
                onClick={() => setGuideTab('none')}
                aria-label="收起向导"
              >
                <IconClose size={14} />
              </button>
            </div>

            {guideTab === 'desktop' ? (
              <div className="deploy-guide__body">
                <p>
                  <strong>Windows（Docker Desktop）：</strong>直接双击项目根目录的{' '}
                  <code className="inline-code">桌面一键配置启动.bat</code>，会弹出系统原生文件夹选择框：
                  连续勾选任意盘符/文件夹、选读写或只读权限后自动生成配置并打开浏览器。
                </p>
                <p style={{ marginTop: 6 }}>
                  <strong>macOS / Linux：</strong>在项目目录运行交互向导（macOS 会调起 Finder 选文件夹）：
                </p>
                <div className="auth-wizard__copy-row">
                  <pre className="deploy-guide__code" style={{ flex: 1, margin: '4px 0' }}>
                    {unixCmd}
                  </pre>
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => void copySnippet(unixCmd, '桌面启动命令')}
                  >
                    <IconCopy size={13} /> 复制命令
                  </button>
                </div>
              </div>
            ) : guideTab === 'nas' ? (
              <div className="deploy-guide__body">
                <p>
                  只需把总影片父目录一次性挂载到容器 <code className="inline-code">{mediaRoot}</code>，
                  之后所有子目录都在网页「浏览并批量添加」里直接勾选：
                </p>
                <div className="auth-wizard__controls">
                  <input
                    type="text"
                    className="text-input"
                    value={nasHostPath}
                    onChange={(event) => setNasHostPath(event.target.value)}
                    placeholder="NAS 宿主机父目录，如 /vol1/1000/影视"
                    aria-label="NAS 宿主机父目录路径"
                  />
                  <label className="dir-browser__autoscan">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={nasReadOnly}
                      onChange={(event) => setNasReadOnly(event.target.checked)}
                    />
                    <span>只读挂载（:ro，防误删）</span>
                  </label>
                </div>
                <div className="auth-wizard__presets">
                  <label className="dir-browser__autoscan" style={{ marginRight: 8 }}>
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={nasUseUid}
                      onChange={(event) => setNasUseUid(event.target.checked)}
                    />
                    <span>非 root 运行（PUID/PGID=1000）</span>
                  </label>
                  <span className="muted" style={{ fontSize: 11.5 }}>常见示例：</span>
                  {[
                    { label: '飞牛 fnOS', path: '/vol1/1000/影视' },
                    { label: '群晖 Synology', path: '/volume1/video' },
                    { label: '绿联 / 极空间', path: '/mnt/media' },
                    { label: '通用 Linux', path: '/data/movies' },
                  ].map((preset) => (
                    <button
                      key={preset.path}
                      type="button"
                      className="btn btn--ghost btn--sm"
                      onClick={() => setNasHostPath(preset.path)}
                    >
                      {preset.label}
                    </button>
                  ))}
                </div>
                <div className="auth-wizard__copy-row">
                  <pre className="deploy-guide__code" style={{ flex: 1, margin: '4px 0' }}>
                    {nasComposeSnippet}
                  </pre>
                  <button
                    type="button"
                    className="btn btn--primary btn--sm"
                    onClick={() => void copySnippet(nasComposeSnippet, 'NAS Compose 挂载片段')}
                  >
                    <IconCopy size={13} /> 一键复制
                  </button>
                </div>
              </div>
            ) : (
              <div className="deploy-guide__body">
                <p className="field-hint">
                  • <strong>显示「仅浏览(只读)」：</strong>代表挂载加了 <code className="inline-code">:ro</code>{' '}
                  或宿主机权限只读。仍可正常看图和预览原片，但「不保留」页无法物理删原片；去掉{' '}
                  <code className="inline-code">:ro</code> 并重建容器即可。
                  <br />• <strong>显示「无权限」或「路径不存在」：</strong>
                  飞牛/群晖需确认共享文件夹 ACL 允许容器 UID/GID 访问（通常 UID 1000 或 PUID）；
                  <br />• <strong>Windows Docker Desktop：</strong>在 Docker Desktop → Settings → Resources →
                  File Sharing 勾选对应盘符或直接双击 <code className="inline-code">桌面一键配置启动.bat</code>。
                  <br />• <strong>macOS 外接硬盘：</strong>需在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」授予 Docker。
                </p>
              </div>
            )}
          </div>
        );
      })() : null}

      {!desktopMode && showManualAdd ? (
        <form className="directory-add" onSubmit={handleManualAdd} noValidate>
          <div className="directory-add__row">
            <input
              className="text-input"
              type="text"
              placeholder={`容器内路径，例如 ${mediaRoot}/电影`}
              value={addPath}
              onChange={(event) => setAddPath(event.target.value)}
              aria-label="目录容器路径"
              disabled={adding}
            />
            <input
              className="text-input"
              type="text"
              placeholder="显示名称（留空则自动取真实文件夹名）"
              value={addName}
              onChange={(event) => setAddName(event.target.value)}
              aria-label="目录名称"
              disabled={adding}
              maxLength={100}
            />
            <button type="submit" className="btn btn--primary" disabled={adding}>
              {adding ? <Spinner size={14} /> : null}
              添加
            </button>
          </div>
          {addError ? <p className="field-error">{addError}</p> : null}
        </form>
      ) : null}

      {error ? (
        <ErrorState title="目录读取失败" message={error} onRetry={() => void load()} compact />
      ) : loading && items.length === 0 ? (
        <p className="muted">
          <Spinner size={14} /> 正在读取目录…
        </p>
      ) : items.length === 0 ? (
        <EmptyState
          title="还没有添加媒体目录"
          description={
            desktopMode
              ? '点击下方「选择本地文件夹」，弹出系统窗口勾选电脑上的任意影片文件夹即可自动扫描。'
              : `点击下方按钮从 ${mediaRoot} 一键多选添加已挂载目录，或先看上方「一键授权向导」完成挂载。`
          }
          compact
          actions={
            desktopMode ? (
              <button
                type="button"
                className="btn btn--primary btn--sm"
                onClick={() => void handleNativePick()}
              >
                <IconPlus size={14} />
                选择本地文件夹
              </button>
            ) : (
              <button
                type="button"
                className="btn btn--primary btn--sm"
                onClick={() => setBrowserOpen(true)}
              >
                <IconPlus size={14} />
                浏览并一键添加目录
              </button>
            )
          }
        />
      ) : (
        <ul className="directory-list">
          {items.map((item) => {
            const editing = editingId === item.id;
            const saving = savingEdit === item.id;
            return (
              <li key={item.id} className="directory-row">
                {editing ? (
                  <div className="directory-row__edit">
                    <input
                      className="text-input"
                      value={editPath}
                      onChange={(event) => setEditPath(event.target.value)}
                      aria-label="编辑目录路径"
                      disabled={saving}
                    />
                    <input
                      className="text-input"
                      value={editName}
                      onChange={(event) => setEditName(event.target.value)}
                      aria-label="编辑目录名称"
                      maxLength={100}
                      disabled={saving}
                    />
                    <div className="directory-row__edit-actions">
                      <button
                        type="button"
                        className="btn btn--primary btn--sm"
                        onClick={() => void saveEdit(item)}
                        disabled={saving}
                      >
                        {saving ? <Spinner size={13} /> : null}
                        保存
                      </button>
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        onClick={cancelEdit}
                        disabled={saving}
                      >
                        取消
                      </button>
                    </div>
                    {editError ? <p className="field-error">{editError}</p> : null}
                  </div>
                ) : (
                  <>
                    <div className="directory-row__main">
                      <div className="directory-row__title">
                        <span className="directory-row__name">{item.name || '未命名目录'}</span>
                        {!item.exists ? (
                          <span className="badge tone tone--danger">路径不存在</span>
                        ) : !item.readable ? (
                          <span className="badge tone tone--danger">不可读</span>
                        ) : item.writable ? (
                          <span className="badge tone tone--ok">
                            <IconShield size={11} /> 可读写（支持删除）
                          </span>
                        ) : (
                          <span className="badge tone tone--warn">只读挂载（不可删源文件）</span>
                        )}
                        <span className="muted directory-row__count">{item.file_count} 个文件</span>
                      </div>
                      <code className="directory-row__path" title={item.path}>
                        {item.path}
                      </code>
                      {item.permission_hint && !item.writable ? (
                        <p className="field-hint">{item.permission_hint}</p>
                      ) : null}
                      {item.exclude_paths.length > 0 ? (
                        <div className="directory-row__excludes">
                          <span className="muted">已排除子目录：</span>
                          {item.exclude_paths.map((rel) => (
                            <span key={rel} className="exclude-chip">
                              {rel}
                            </span>
                          ))}
                        </div>
                      ) : null}
                    </div>
                    <div className="directory-row__actions">
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        onClick={() => setExcludeTarget(item)}
                        disabled={!item.readable}
                        title="勾选不扫描的子目录（如 手机相册）"
                      >
                        排除子目录{item.exclude_paths.length > 0 ? ` (${item.exclude_paths.length})` : ''}
                      </button>
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        onClick={() => beginEdit(item)}
                      >
                        改名/编辑
                      </button>
                      <button
                        type="button"
                        className="btn btn--danger-outline btn--sm"
                        onClick={() => {
                          setDeleteTarget(item);
                          setDeleteError(null);
                        }}
                        aria-label={`移除目录 ${item.name}`}
                      >
                        <IconTrash size={13} />
                        移除
                      </button>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <div className="settings-subsection">
        <h4>全局排除目录名</h4>
        <p className="field-hint">
          无论在哪个媒体库下，遇到同名文件夹（如 <code className="inline-code">手机相册</code>、
          <code className="inline-code">备份</code>）都会跳过不扫描；新排除的目录内原有影片会在下次扫描时自动隐藏。
        </p>
        <div className="exclude-global">
          <div className="exclude-global__input">
            <input
              type="text"
              className="text-input"
              placeholder="输入要排除的文件夹名称，如 手机相册"
              value={globalExcludeInput}
              onChange={(event) => setGlobalExcludeInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault();
                  addGlobalExclude();
                }
              }}
              maxLength={100}
            />
            <button type="button" className="btn btn--ghost" onClick={addGlobalExclude}>
              添加排除词
            </button>
          </div>
          {globalExcludes.length > 0 ? (
            <div className="exclude-chips">
              {globalExcludes.map((name) => (
                <span key={name} className="exclude-chip exclude-chip--removable">
                  {name}
                  <button
                    type="button"
                    className="exclude-chip__remove"
                    onClick={() => removeGlobalExclude(name)}
                    aria-label={`移除排除目录名 ${name}`}
                  >
                    <IconClose size={11} />
                  </button>
                </span>
              ))}
            </div>
          ) : null}
        </div>
      </div>

      <DirectoryBrowserModal
        open={browserOpen}
        mode="pick"
        busy={adding}
        onClose={() => setBrowserOpen(false)}
        onPickDirectory={(path, name) => createDirectory(path, name)}
        onPickDirectories={createDirectoriesBatch}
        onOpenAuthGuide={() => {
          setBrowserOpen(false);
          setGuideTab('desktop');
        }}
      />

      <DirectoryBrowserModal
        open={excludeTarget !== null}
        mode="exclude"
        rootPath={excludeTarget?.path}
        initialExcluded={excludeTarget?.exclude_paths}
        busy={excludeBusy}
        onClose={() => setExcludeTarget(null)}
        onSaveExcludes={saveDirectoryExcludes}
      />

      <ConfirmDialog
        open={deleteTarget !== null}
        title="移除媒体目录"
        danger
        busy={deleteBusy}
        error={deleteError}
        confirmLabel="确认移除"
        onCancel={() => {
          if (deleteBusy) return;
          setDeleteTarget(null);
          setDeleteError(null);
        }}
        onConfirm={() => void confirmDelete()}
        warning={
          <>
            只移除目录配置，<strong>不会删除任何源文件</strong>。相关影片记录会被隐藏（标记为缺失）；
            重新添加同一路径并扫描即可恢复原有分类。
          </>
        }
      >
        {deleteTarget ? (
          <p>
            将移除目录 <code className="inline-code">{deleteTarget.path}</code>
            {deleteTarget.file_count > 0 ? `（关联 ${deleteTarget.file_count} 个文件）` : ''}。
          </p>
        ) : null}
      </ConfirmDialog>
    </SettingsCard>
  );
}
