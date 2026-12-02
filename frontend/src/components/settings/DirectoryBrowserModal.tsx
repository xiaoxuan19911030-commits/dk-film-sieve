import { useCallback, useEffect, useRef, useState } from 'react';
import { errorMessage, isAbortError } from '../../api/client';
import { directoriesApi } from '../../api/directories';
import type { DirectoryBrowseResponse } from '../../types/api';
import { Modal } from '../common/Modal';
import { Spinner } from '../common/Spinner';
import { IconCheck, IconChevronRight, IconFolder, IconShield, IconWarning } from '../Icons';

const EMPTY_EXCLUDES: readonly string[] = [];

export interface PickedDirectoryInput {
  path: string;
  name: string;
}

interface DirectoryBrowserModalProps {
  open: boolean;
  mode: 'pick' | 'exclude';
  rootPath?: string;
  initialExcluded?: string[];
  busy?: boolean;
  onClose: () => void;
  onPickDirectory?: (path: string, name: string) => Promise<void> | void;
  onPickDirectories?: (items: PickedDirectoryInput[], autoScan: boolean) => Promise<void> | void;
  onSaveExcludes?: (excludePaths: string[]) => Promise<void> | void;
  onOpenAuthGuide?: () => void;
}

function relativeToRoot(root: string, target: string): string {
  const normRoot = root.replace(/\\/g, '/').replace(/\/+$/, '');
  const normTarget = target.replace(/\\/g, '/').replace(/\/+$/, '');
  if (normTarget === normRoot) return '';
  if (normTarget.startsWith(`${normRoot}/`)) {
    return normTarget.slice(normRoot.length + 1);
  }
  return normTarget.split('/').pop() || normTarget;
}

export function DirectoryBrowserModal({
  open,
  mode,
  rootPath,
  initialExcluded,
  busy = false,
  onClose,
  onPickDirectory,
  onPickDirectories,
  onSaveExcludes,
  onOpenAuthGuide,
}: DirectoryBrowserModalProps) {
  const [data, setData] = useState<DirectoryBrowseResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedExcludes, setSelectedExcludes] = useState<Set<string>>(new Set());
  const [selectedPicks, setSelectedPicks] = useState<Map<string, string>>(new Map());
  const [autoScan, setAutoScan] = useState(false);

  const initialExcludedRef = useRef<readonly string[]>(initialExcluded ?? EMPTY_EXCLUDES);
  initialExcludedRef.current = initialExcluded ?? EMPTY_EXCLUDES;
  const abortRef = useRef<AbortController | null>(null);
  const reqSeqRef = useRef(0);

  const loadPath = useCallback(async (target?: string) => {
    const seq = ++reqSeqRef.current;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setError(null);
    try {
      const resp = await directoriesApi.browse(target, controller.signal);
      if (seq !== reqSeqRef.current) return;
      setData(resp);
    } catch (err) {
      if (isAbortError(err) || seq !== reqSeqRef.current) return;
      setError(errorMessage(err, '读取目录列表失败'));
    } finally {
      if (seq === reqSeqRef.current) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    if (!open) {
      abortRef.current?.abort();
      abortRef.current = null;
      return;
    }
    setSelectedPicks(new Map());
    setSelectedExcludes(new Set(mode === 'exclude' ? initialExcludedRef.current : []));
    void loadPath(mode === 'exclude' ? rootPath : undefined);
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [open, mode, rootPath, loadPath]);

  const toggleExclude = (rel: string) => {
    if (!rel) return;
    setSelectedExcludes((prev) => {
      const next = new Set(prev);
      if (next.has(rel)) next.delete(rel);
      else next.add(rel);
      return next;
    });
  };

  const togglePick = (path: string, name: string) => {
    setSelectedPicks((prev) => {
      const next = new Map(prev);
      if (next.has(path)) next.delete(path);
      else next.set(path, name);
      return next;
    });
  };

  const addSingle = async (path: string, name: string) => {
    if (onPickDirectories) {
      await onPickDirectories([{ path, name }], autoScan);
      return;
    }
    await onPickDirectory?.(path, name);
  };

  const addSelectedBatch = async () => {
    if (selectedPicks.size === 0 || busy) return;
    const picked = Array.from(selectedPicks.entries()).map(([path, name]) => ({ path, name }));
    if (onPickDirectories) {
      await onPickDirectories(picked, autoScan);
      return;
    }
    for (const item of picked) {
      await onPickDirectory?.(item.path, item.name);
    }
  };

  const addableEntries = (data?.items ?? []).filter(
    (entry) => entry.readable && !entry.already_added && !entry.overlap_with,
  );
  const firstRunAllAddable =
    mode === 'pick' &&
    Boolean(data?.current_path) &&
    addableEntries.length > 0 &&
    (data?.items ?? []).every((entry) => !entry.already_added);
  const allPageSelected =
    addableEntries.length > 0 && addableEntries.every((entry) => selectedPicks.has(entry.path));

  const addAllOnPage = async () => {
    if (addableEntries.length === 0 || busy) return;
    const picked = addableEntries.map((entry) => ({ path: entry.path, name: entry.name }));
    if (onPickDirectories) {
      await onPickDirectories(picked, autoScan);
      return;
    }
    for (const item of picked) {
      await onPickDirectory?.(item.path, item.name);
    }
  };

  const toggleSelectAllPage = () => {
    setSelectedPicks((prev) => {
      const next = new Map(prev);
      if (allPageSelected) {
        for (const entry of addableEntries) next.delete(entry.path);
      } else {
        for (const entry of addableEntries) next.set(entry.path, entry.name);
      }
      return next;
    });
  };

  const baseRoot = rootPath || data?.media_root || '/media';

  return (
    <Modal
      open={open}
      width="lg"
      title={mode === 'pick' ? '浏览并批量添加媒体目录' : '选择要排除的子目录'}
      onClose={busy ? () => {} : onClose}
      footer={
        mode === 'exclude' ? (
          <>
            <button type="button" className="btn btn--ghost" onClick={onClose} disabled={busy}>
              取消
            </button>
            <button
              type="button"
              className="btn btn--primary"
              disabled={busy}
              onClick={() => void onSaveExcludes?.([...selectedExcludes])}
            >
              {busy ? <Spinner size={14} /> : null}
              保存排除规则（{selectedExcludes.size} 项）
            </button>
          </>
        ) : (
          <div className="dir-browser__footer-row">
            <label className="dir-browser__autoscan">
              <input
                type="checkbox"
                className="checkbox"
                checked={autoScan}
                disabled={busy}
                onChange={(event) => setAutoScan(event.target.checked)}
              />
              <span>添加后立即扫描</span>
            </label>
            <div className="dir-browser__footer-actions">
              <button type="button" className="btn btn--ghost" onClick={onClose} disabled={busy}>
                关闭
              </button>
              <button
                type="button"
                className="btn btn--primary"
                disabled={busy || selectedPicks.size === 0}
                onClick={() => void addSelectedBatch()}
              >
                {busy ? <Spinner size={14} /> : null}
                一键添加已选目录（{selectedPicks.size}）
              </button>
            </div>
          </div>
        )
      }
    >
      <div className="dir-browser">
        <div className="dir-browser__bar">
          <div className="dir-breadcrumbs" aria-label="目录路径面包屑">
            {(data?.breadcrumbs ?? []).map((crumb, index, arr) => {
              const lockedOut =
                mode === 'exclude' &&
                rootPath &&
                crumb.path.length < rootPath.length;
              const isLast = index === arr.length - 1;
              return (
                <span key={crumb.path} className="dir-breadcrumbs__item">
                  {index > 0 ? <IconChevronRight size={13} /> : null}
                  <button
                    type="button"
                    className={`dir-breadcrumbs__btn${isLast ? ' is-current' : ''}`}
                    disabled={loading || isLast || Boolean(lockedOut)}
                    onClick={() => void loadPath(crumb.path)}
                  >
                    {crumb.name}
                  </button>
                </span>
              );
            })}
          </div>
          {mode === 'pick' && data ? (
            <div className="dir-browser__toolbar">
              {firstRunAllAddable ? (
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  disabled={busy || loading}
                  onClick={() => void addAllOnPage()}
                >
                  一键添加全部目录 ({addableEntries.length})
                </button>
              ) : null}
              {addableEntries.length > 0 ? (
                <button
                  type="button"
                  className="btn btn--ghost btn--sm"
                  disabled={busy || loading}
                  onClick={toggleSelectAllPage}
                >
                  {allPageSelected
                    ? '取消全选本页'
                    : `全选可添加项 (${addableEntries.length})`}
                </button>
              ) : null}
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                disabled={
                  busy ||
                  loading ||
                  !data.current_path ||
                  !data.readable ||
                  Boolean(data.current_already_added) ||
                  Boolean(data.current_overlap_with)
                }
                onClick={() => {
                  const folderName =
                    data.current_path === data.media_root
                      ? '媒体根目录'
                      : data.breadcrumbs[data.breadcrumbs.length - 1]?.name || data.current_path;
                  void addSingle(data.current_path, folderName);
                }}
                title={
                  !data.current_path
                    ? '请先双击进入某个磁盘再添加文件夹'
                    : data.current_already_added
                      ? '当前目录已添加'
                      : data.current_overlap_with
                        ? `与「${data.current_overlap_with}」存在包含重合`
                        : `直接添加当前目录：${data.current_path}`
                }
              >
                {data.current_already_added && data.current_path ? '当前目录已添加' : '添加当前目录'}
              </button>
            </div>
          ) : null}
        </div>

        {data?.permission_hint ? (
          <div className="dir-browser__hint">
            <IconWarning size={14} />
            <span>{data.permission_hint}</span>
          </div>
        ) : null}

        {mode === 'pick' && (data?.direct_video_count ?? 0) > 0 && !data?.current_already_added ? (
          <div className="dir-browser__hint">
            <IconFolder size={14} />
            <span>
              当前目录直接包含 <strong>{data?.direct_video_count}</strong> 部影片，可点击右上角「添加当前目录」直接导入筛选。
            </span>
          </div>
        ) : null}

        {error ? (
          <div className="dir-browser__error-box">
            <p className="field-error">{error}</p>
            <button
              type="button"
              className="btn btn--ghost btn--sm"
              onClick={() => void loadPath(data?.current_path ?? (mode === 'exclude' ? rootPath : undefined))}
            >
              重试读取
            </button>
          </div>
        ) : loading ? (
          <p className="muted dir-browser__loading">
            <Spinner size={15} /> 正在读取文件夹…
          </p>
        ) : !data || (data.items.length === 0 && (data.direct_video_count ?? 0) === 0) ? (
          mode === 'pick' && data && data.current_path === data.media_root ? (
            <div className="dir-browser__empty-box">
              <p className="muted">
                容器内 <code className="inline-code">{data.media_root}</code> 下还没有挂载任何文件夹或影片。
                请先通过桌面一键脚本或 NAS Compose 挂载你的影片目录，再来此处勾选授权。
              </p>
              {onOpenAuthGuide ? (
                <button
                  type="button"
                  className="btn btn--primary btn--sm"
                  onClick={onOpenAuthGuide}
                >
                  查看一键目录授权向导
                </button>
              ) : null}
            </div>
          ) : (
            <p className="muted dir-browser__empty">当前目录下没有子文件夹。</p>
          )
        ) : !data || data.items.length === 0 ? (
          <p className="muted dir-browser__empty">当前目录下没有更多子文件夹，可直接点右上角「添加当前目录」。</p>
        ) : (
          <ul className="dir-browser__list">
            {data.items.map((entry) => {
              const rel = relativeToRoot(baseRoot, entry.path);
              const excluded = selectedExcludes.has(rel);
              const addable = entry.readable && !entry.already_added && !entry.overlap_with;
              const picked = selectedPicks.has(entry.path);
              return (
                <li key={entry.path} className={`dir-browser__row${picked ? ' is-selected' : ''}`}>
                  {mode === 'pick' ? (
                    <label
                      className="dir-browser__pick-check"
                      title={addable ? '勾选批量添加' : undefined}
                    >
                      <input
                        type="checkbox"
                        className="checkbox"
                        checked={picked}
                        disabled={busy || !addable}
                        onChange={() => togglePick(entry.path, entry.name)}
                      />
                    </label>
                  ) : null}

                  <button
                    type="button"
                    className="dir-browser__nav"
                    disabled={!entry.readable || !entry.has_children}
                    onClick={() => void loadPath(entry.path)}
                    title={entry.has_children ? '点击进入子目录' : '没有更深子目录'}
                  >
                    <IconFolder size={16} />
                    <span className="dir-browser__name">{entry.name}</span>
                    {entry.has_children ? <IconChevronRight size={14} /> : null}
                  </button>

                  <div className="dir-browser__badges">
                    {!entry.readable ? (
                      <span className="badge tone tone--danger">无权限</span>
                    ) : entry.writable ? (
                      <span className="badge tone tone--ok">
                        <IconShield size={11} /> 可读可删
                      </span>
                    ) : (
                      <span className="badge tone tone--warn">仅浏览(只读)</span>
                    )}
                    {mode === 'pick' ? (
                      entry.already_added ? (
                        <span className="badge tone tone--info">
                          <IconCheck size={11} /> 已添加
                        </span>
                      ) : entry.overlap_with ? (
                        <span className="badge tone tone--muted">
                          与「{entry.overlap_with}」重合
                        </span>
                      ) : null
                    ) : null}
                  </div>

                  <div className="dir-browser__action">
                    {mode === 'pick' ? (
                      <button
                        type="button"
                        className="btn btn--ghost btn--sm"
                        disabled={busy || !addable}
                        onClick={() => void addSingle(entry.path, entry.name)}
                      >
                        添加
                      </button>
                    ) : (
                      <label className="dir-exclude-check">
                        <input
                          type="checkbox"
                          className="checkbox"
                          checked={excluded}
                          onChange={() => toggleExclude(rel)}
                        />
                        <span>{excluded ? '已排除' : '排除'}</span>
                      </label>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </Modal>
  );
}
