import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { errorMessage, isAbortError } from '../../api/client';
import { deleteApi } from '../../api/delete';
import { directoriesApi } from '../../api/directories';
import { moviesApi } from '../../api/movies';
import { useStats } from '../../context/StatsContext';
import { useToast } from '../../context/ToastContext';
import type { AppRoute } from '../../hooks/useHashRoute';
import { useMovieScreenshots } from '../../hooks/useMovieScreenshots';
import { formatBytes, formatDuration, percent } from '../../lib/format';
import {
  DELETE_STATUS_LABELS,
  DELETE_STATUS_TONE,
  SCREENSHOT_STATUS_LABELS,
  SCREENSHOT_STATUS_TONE,
  isDeleteJobActive,
} from '../../lib/labels';
import type {
  DeleteItem,
  DeleteJob,
  DirectoryItem,
  MoviePage,
  MovieSummary,
  SortOption,
} from '../../types/api';
import { ConfirmDialog } from '../common/ConfirmDialog';
import { EmptyState } from '../common/EmptyState';
import { ErrorState } from '../common/ErrorState';
import { Spinner } from '../common/Spinner';
import { Lightbox } from '../filter/Lightbox';
import { VideoPreviewModal } from '../filter/VideoPreviewModal';
import {
  IconCheckSquare,
  IconClose,
  IconFolder,
  IconImage,
  IconPlay,
  IconRefresh,
  IconSearch,
  IconTrash,
} from '../Icons';

interface TrashPageProps {
  onNavigate: (route: AppRoute) => void;
}

type TrashSort = 'id_desc' | SortOption;

const TRASH_SORT_OPTIONS: { value: TrashSort; label: string }[] = [
  { value: 'id_desc', label: '最近加入不保留' },
  { value: 'size_desc', label: '体积大 → 小（优先删大文件）' },
  { value: 'size_asc', label: '体积小 → 大' },
  { value: 'duration_desc', label: '时长长 → 短' },
  { value: 'folder_asc', label: '按文件夹顺序' },
  { value: 'newest', label: '最新文件优先' },
];

function TrashScreenshotViewer({
  movieId,
  filename,
  onClose,
  onPreviewVideo,
}: {
  movieId: number;
  filename: string;
  onClose: () => void;
  onPreviewVideo: () => void;
}) {
  const { state, retry } = useMovieScreenshots(movieId, null);
  const [index, setIndex] = useState(0);
  return (
    <Lightbox
      open
      title={filename}
      images={state.screenshots}
      index={index}
      status={state.status}
      error={state.error}
      loading={state.loading}
      retrying={state.retrying}
      onIndexChange={setIndex}
      onClose={onClose}
      onRetry={retry}
      onPreviewVideo={onPreviewVideo}
    />
  );
}

export function TrashPage({ onNavigate }: TrashPageProps) {
  const toast = useToast();
  const { stats, refresh: refreshStats } = useStats();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(24);
  const [searchInput, setSearchInput] = useState('');
  const [query, setQuery] = useState('');
  const [directoryId, setDirectoryId] = useState<number | null>(null);
  const [sort, setSort] = useState<TrashSort>('size_desc');
  const [directories, setDirectories] = useState<DirectoryItem[]>([]);
  const queryRef = useRef('');
  const [data, setData] = useState<MoviePage | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const knownSizesRef = useRef<Map<number, number>>(new Map());
  const [allFilteredMeta, setAllFilteredMeta] = useState<{
    ids: Set<number>;
    totalBytes: number;
  } | null>(null);
  const [selectingAll, setSelectingAll] = useState(false);
  const [rowBusyId, setRowBusyId] = useState<number | null>(null);
  const [pendingDeleteIds, setPendingDeleteIds] = useState<number[] | null>(null);
  const [deleteSubmitting, setDeleteSubmitting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [jobId, setJobId] = useState<number | null>(null);
  const [job, setJob] = useState<DeleteJob | null>(null);
  const [jobLoading, setJobLoading] = useState(false);
  const [jobError, setJobError] = useState<string | null>(null);
  const [failedItems, setFailedItems] = useState<DeleteItem[]>([]);
  const [failedItemsLoading, setFailedItemsLoading] = useState(false);
  const [retryingFailed, setRetryingFailed] = useState(false);
  const [refreshTick, setRefreshTick] = useState(0);
  const [lightboxMovie, setLightboxMovie] = useState<{
    movieId: number;
    filename: string;
    size: number;
    duration: number;
  } | null>(null);
  const [videoPreview, setVideoPreview] = useState<{
    id: number;
    filename: string;
    size?: number;
    duration?: number;
  } | null>(null);
  const ignoreJobRef = useRef<Set<number>>(new Set());
  const notifiedJobRef = useRef<Set<number>>(new Set());

  useEffect(() => {
    let cancelled = false;
    directoriesApi
      .list()
      .then((res) => {
        if (!cancelled) setDirectories(res.items);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const next = searchInput.trim();
      if (next === queryRef.current) return;
      queryRef.current = next;
      setQuery(next);
      setPage(1);
      setSelectedIds(new Set());
      setAllFilteredMeta(null);
    }, 320);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    moviesApi
      .list(
        {
          category: 'trash',
          page,
          page_size: pageSize,
          q: query || undefined,
          directory_id: directoryId,
          sort,
        },
        controller.signal,
      )
      .then((response) => {
        for (const item of response.items) {
          knownSizesRef.current.set(item.id, item.size || 0);
        }
        setData(response);
        setLoading(false);
        if (response.total_pages > 0 && page > response.total_pages) {
          setPage(response.total_pages);
        }
      })
      .catch((err: unknown) => {
        if (isAbortError(err)) return;
        setError(errorMessage(err, '加载不保留列表失败'));
        setLoading(false);
      });
    return () => controller.abort();
  }, [page, pageSize, query, directoryId, sort, refreshTick]);

  const loadFailedItems = useCallback(
    async (id: number) => {
      setFailedItemsLoading(true);
      try {
        const response = await deleteApi.items(id, { status: 'failed', page: 1, page_size: 100 });
        setFailedItems(response.items);
      } catch (err) {
        toast.error(`加载失败明细失败：${errorMessage(err)}`);
      } finally {
        setFailedItemsLoading(false);
      }
    },
    [toast],
  );

  useEffect(() => {
    if (jobId === null) return;
    let cancelled = false;
    let timer: number | undefined;
    setJobLoading(true);
    setJobError(null);

    const poll = async () => {
      try {
        const next = await deleteApi.job(jobId);
        if (cancelled) return;
        setJob(next);
        setJobLoading(false);
        setJobError(null);
        if (isDeleteJobActive(next.status)) {
          timer = window.setTimeout(() => void poll(), 1000);
          return;
        }
        ignoreJobRef.current.add(next.id);
        setSelectedIds(new Set());
        setAllFilteredMeta(null);
        setRefreshTick((tick) => tick + 1);
        refreshStats();
        if (next.failed > 0) {
          void loadFailedItems(next.id);
        }
        if (!notifiedJobRef.current.has(next.id)) {
          notifiedJobRef.current.add(next.id);
          if (next.status === 'completed') {
            toast.success(`删除完成：成功删除 ${next.succeeded} 部影片`);
          } else if (next.succeeded > 0) {
            toast.info(`删除完成：成功 ${next.succeeded} 部，失败 ${next.failed} 部`);
          } else {
            toast.error(`删除任务失败：${next.failed} 部影片未删除，请查看失败原因`);
          }
        }
      } catch (err) {
        if (cancelled || isAbortError(err)) return;
        setJobLoading(false);
        setJobError(errorMessage(err, '获取删除进度失败'));
        timer = window.setTimeout(() => void poll(), 2000);
      }
    };

    void poll();
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [jobId, loadFailedItems, refreshStats, toast]);

  const activeJobId = stats?.delete.active_job_id ?? null;
  useEffect(() => {
    if (activeJobId === null || jobId !== null || ignoreJobRef.current.has(activeJobId)) return;
    setJobId(activeJobId);
    setJob(null);
    setFailedItems([]);
  }, [activeJobId, jobId]);

  const pageIds = useMemo(() => (data?.items ?? []).map((item) => item.id), [data]);
  const allPageSelected = pageIds.length > 0 && pageIds.every((id) => selectedIds.has(id));
  const totalPages = data?.total_pages ?? 0;
  const trashCount = stats?.counts.trash ?? data?.counts.trash ?? null;
  const totalTrashBytes = stats?.trash_bytes ?? data?.total_bytes ?? null;
  const filteredTotalBytes = data?.total_bytes ?? null;

  const selectedStats = useMemo(() => {
    if (selectedIds.size === 0) return { bytes: 0, partial: false };
    if (
      allFilteredMeta &&
      selectedIds.size === allFilteredMeta.ids.size &&
      [...selectedIds].every((id) => allFilteredMeta.ids.has(id))
    ) {
      return { bytes: allFilteredMeta.totalBytes, partial: false };
    }
    let bytes = 0;
    let partial = false;
    for (const id of selectedIds) {
      const val = knownSizesRef.current.get(id);
      if (val === undefined) {
        partial = true;
      } else {
        bytes += val;
      }
    }
    return { bytes, partial };
  }, [selectedIds, allFilteredMeta]);

  const confirmDeleteBytes = useMemo(() => {
    if (!pendingDeleteIds || pendingDeleteIds.length === 0) return null;
    if (
      allFilteredMeta &&
      pendingDeleteIds.length === allFilteredMeta.ids.size &&
      pendingDeleteIds.every((id) => allFilteredMeta.ids.has(id))
    ) {
      return allFilteredMeta.totalBytes;
    }
    let sum = 0;
    for (const id of pendingDeleteIds) {
      const v = knownSizesRef.current.get(id);
      if (v === undefined) return null;
      sum += v;
    }
    return sum;
  }, [pendingDeleteIds, allFilteredMeta]);

  const toggleSelect = useCallback((id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);

  const togglePageSelection = () => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (allPageSelected) {
        for (const id of pageIds) next.delete(id);
      } else {
        for (const id of pageIds) next.add(id);
      }
      return next;
    });
  };

  const selectAllFiltered = async () => {
    if (selectingAll) return;
    setSelectingAll(true);
    try {
      const response = await moviesApi.ids({
        category: 'trash',
        q: query || undefined,
        directory_id: directoryId,
        sort,
      });
      const idSet = new Set(response.ids);
      setSelectedIds(idSet);
      setAllFilteredMeta({
        ids: idSet,
        totalBytes: response.total_bytes ?? data?.total_bytes ?? 0,
      });
      toast.info(
        `已选择当前筛选结果共 ${response.total} 部影片${
          typeof response.total_bytes === 'number'
            ? `（预计释放 ${formatBytes(response.total_bytes)}）`
            : ''
        }`,
      );
    } catch (err) {
      toast.error(`全选失败：${errorMessage(err)}`);
    } finally {
      setSelectingAll(false);
    }
  };

  const moveMovie = async (movie: MovieSummary, category: 'keep' | 'unclassified') => {
    if (rowBusyId !== null) return;
    setRowBusyId(movie.id);
    try {
      await moviesApi.setCategory(movie.id, category);
      toast.success(
        category === 'keep' ? `已保留：${movie.filename}` : `已移回未分类：${movie.filename}`,
      );
      setSelectedIds((prev) => {
        const next = new Set(prev);
        next.delete(movie.id);
        return next;
      });
      setAllFilteredMeta(null);
      setRefreshTick((tick) => tick + 1);
      refreshStats();
    } catch (err) {
      toast.error(`操作失败：${errorMessage(err)}`);
    } finally {
      setRowBusyId(null);
    }
  };

  const submitDelete = async () => {
    if (!pendingDeleteIds || deleteSubmitting) return;
    setDeleteSubmitting(true);
    setDeleteError(null);
    try {
      const response = await deleteApi.create(pendingDeleteIds);
      setPendingDeleteIds(null);
      setJobId(response.job.id);
      setJob(response.job);
      setJobLoading(true);
      setFailedItems([]);
      setJobError(null);
      toast.info(`已创建删除任务，共 ${response.job.total} 部影片`);
      refreshStats();
    } catch (err) {
      const message = errorMessage(err, '创建删除任务失败');
      const invalidIds =
        err && typeof err === 'object' && 'invalidIds' in err
          ? (err as { invalidIds: number[] | null }).invalidIds
          : null;
      if (invalidIds && invalidIds.length > 0) {
        setPendingDeleteIds(null);
        setDeleteError(null);
        setRefreshTick((tick) => tick + 1);
        refreshStats();
        toast.error(`${message}（${invalidIds.length} 部影片状态已变化，列表已刷新）`);
      } else {
        setDeleteError(message);
      }
    } finally {
      setDeleteSubmitting(false);
    }
  };

  const retryFailed = async () => {
    if (!job || retryingFailed) return;
    setRetryingFailed(true);
    try {
      const response = await deleteApi.retryFailed(job.id);
      ignoreJobRef.current.delete(job.id);
      setJobId(response.job_id);
      setJob(null);
      setFailedItems([]);
      setJobError(null);
      setJobLoading(true);
      toast.info('已创建失败项重试任务');
      refreshStats();
    } catch (err) {
      toast.error(`重试失败：${errorMessage(err)}`);
    } finally {
      setRetryingFailed(false);
    }
  };

  const closeJobPanel = () => {
    if (jobId !== null) ignoreJobRef.current.add(jobId);
    setJobId(null);
    setJob(null);
    setFailedItems([]);
    setJobError(null);
    setJobLoading(false);
  };

  const confirmCount = pendingDeleteIds?.length ?? 0;
  const jobActive = job ? isDeleteJobActive(job.status) : jobLoading;
  const jobProgress = job ? percent(job.processed, job.total) : 0;

  return (
    <div className="page page--trash">
      <div className="page-intro">
        <div>
          <h2>不保留影片</h2>
          <p>删除会真正移除源影片文件，操作前必须二次确认；也可随时恢复为保留或移回未分类。</p>
        </div>
        <div className="trash-summary-pills">
          <span className="page-intro__count">
            <IconTrash size={15} />
            待清理 {trashCount !== null ? `${trashCount} 部` : '—'}
          </span>
          {typeof totalTrashBytes === 'number' && totalTrashBytes > 0 ? (
            <span className="page-intro__space">
              预计可释放 <b>{formatBytes(totalTrashBytes)}</b>
            </span>
          ) : null}
        </div>
      </div>

      {jobId !== null ? (
        <section className="delete-job-panel" aria-live="polite">
          <header className="delete-job-panel__header">
            <div className="delete-job-panel__title">
              <span className={`badge tone ${job ? DELETE_STATUS_TONE[job.status] : 'tone--info'}`}>
                {job ? DELETE_STATUS_LABELS[job.status] : '读取中'}
              </span>
              <h3>删除任务 #{jobId}</h3>
            </div>
            <button
              type="button"
              className="icon-btn"
              onClick={closeJobPanel}
              aria-label="关闭删除进度面板"
            >
              <IconClose size={17} />
            </button>
          </header>
          {job ? (
            <>
              <div className="progress-track" aria-hidden="true">
                <div className="progress-fill" style={{ width: `${jobProgress}%` }} />
              </div>
              <div className="delete-job-panel__stats">
                <span>
                  进度 {job.processed} / {job.total}
                </span>
                <span className="tone--ok">成功 {job.succeeded}</span>
                <span className={job.failed > 0 ? 'tone--danger' : 'muted'}>失败 {job.failed}</span>
              </div>
              {job.error ? <p className="inline-error">{job.error}</p> : null}
              {jobActive ? (
                <p className="muted delete-job-panel__hint">
                  <Spinner size={13} /> 正在后台删除，请保持页面打开或稍后回来查看。
                </p>
              ) : null}
              {!jobActive && job.failed > 0 ? (
                <div className="delete-failures">
                  <h4>失败原因</h4>
                  {failedItemsLoading ? (
                    <p className="muted">
                      <Spinner size={13} /> 正在加载失败明细…
                    </p>
                  ) : failedItems.length === 0 ? (
                    <p className="muted">没有可展示的失败明细。</p>
                  ) : (
                    <ul className="delete-failures__list">
                      {failedItems.map((item) => (
                        <li key={item.id}>
                          <span className="delete-failures__name" title={item.path}>
                            {item.filename}
                          </span>
                          <span className="delete-failures__reason">{item.error ?? '未知原因'}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                  <button
                    type="button"
                    className="btn btn--ghost btn--sm"
                    onClick={() => void retryFailed()}
                    disabled={retryingFailed}
                  >
                    {retryingFailed ? <Spinner size={13} /> : <IconRefresh size={13} />}
                    重试失败项
                  </button>
                </div>
              ) : null}
            </>
          ) : (
            <p className="muted">
              {jobError ? `${jobError}，正在自动重试…` : '正在获取删除任务状态…'}
              {!jobError ? <Spinner size={13} /> : null}
            </p>
          )}
        </section>
      ) : null}

      <div className="trash-toolbar">
        <div className="trash-toolbar__filters">
          <div className="search-field">
            <IconSearch size={15} />
            <input
              type="search"
              className="text-input text-input--search"
              placeholder="搜索文件名或路径…"
              value={searchInput}
              onChange={(event) => setSearchInput(event.target.value)}
              aria-label="搜索不保留影片"
            />
            {searchInput ? (
              <button
                type="button"
                className="icon-btn icon-btn--sm"
                onClick={() => setSearchInput('')}
                aria-label="清除搜索"
              >
                <IconClose size={14} />
              </button>
            ) : null}
          </div>

          <select
            className="select-input"
            aria-label="按媒体库筛选"
            value={directoryId ?? ''}
            onChange={(event) => {
              setDirectoryId(event.target.value ? Number(event.target.value) : null);
              setPage(1);
              setSelectedIds(new Set());
              setAllFilteredMeta(null);
            }}
          >
            <option value="">全部媒体库</option>
            {directories.map((dir) => (
              <option key={dir.id} value={dir.id}>
                {dir.name}
              </option>
            ))}
          </select>

          <select
            className="select-input"
            aria-label="排序方式"
            value={sort}
            onChange={(event) => {
              setSort(event.target.value as TrashSort);
              setPage(1);
            }}
          >
            {TRASH_SORT_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        <div className="trash-toolbar__actions">
          <span className="muted">
            {data
              ? `当前结果 ${data.total} 部${
                  typeof filteredTotalBytes === 'number' && data.total > 0
                    ? ` · ${formatBytes(filteredTotalBytes)}`
                    : ''
                }`
              : '—'}
          </span>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => {
              setRefreshTick((tick) => tick + 1);
              refreshStats();
            }}
          >
            <IconRefresh size={14} />
            刷新列表
          </button>
        </div>
      </div>

      <div className="selection-bar">
        <div className="selection-bar__info">
          <span>
            已选 <b>{selectedIds.size}</b> 部
          </span>
          {selectedIds.size > 0 ? (
            <span className="selection-bar__space">
              预计释放 <b>{formatBytes(selectedStats.bytes)}</b>
              {selectedStats.partial ? '（含未加载页估算）' : ''}
            </span>
          ) : null}
          {selectedIds.size > 0 ? (
            <button
              type="button"
              className="link-btn"
              onClick={() => {
                setSelectedIds(new Set());
                setAllFilteredMeta(null);
              }}
            >
              取消选择
            </button>
          ) : null}
        </div>
        <div className="selection-bar__actions">
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            onClick={() => void selectAllFiltered()}
            disabled={selectingAll || (data?.total ?? 0) === 0}
            title="选择当前筛选条件下的全部影片"
          >
            {selectingAll ? <Spinner size={13} /> : <IconCheckSquare size={14} />}
            全选当前筛选结果{data && data.total > 0 ? `（${data.total}）` : ''}
          </button>
          <button
            type="button"
            className="btn btn--danger btn--sm"
            onClick={() => setPendingDeleteIds(Array.from(selectedIds))}
            disabled={selectedIds.size === 0}
          >
            <IconTrash size={14} />
            删除选中（{selectedIds.size}）
          </button>
        </div>
      </div>

      {error && !loading ? (
        <ErrorState
          title="不保留列表加载失败"
          message={error}
          onRetry={() => setRefreshTick((tick) => tick + 1)}
        />
      ) : loading && !data ? (
        <div className="trash-list-skeleton" aria-busy="true">
          {Array.from({ length: 4 }, (_, index) => (
            <div key={index} className="trash-row trash-row--skeleton">
              <span className="skeleton-block" />
              <span className="skeleton-block" />
              <span className="skeleton-block" />
            </div>
          ))}
        </div>
      ) : !data || data.items.length === 0 ? (
        <EmptyState
          title={query || directoryId ? '没有匹配的影片' : '不保留列表为空'}
          description={
            query || directoryId
              ? '当前搜索或媒体库筛选条件下没有不保留影片。'
              : '在筛选页把不需要的影片标记为“不保留”后，它们会出现在这里，确认后再批量删除。'
          }
          icon={<IconFolder size={30} />}
          actions={
            query || directoryId ? (
              <button
                type="button"
                className="btn btn--ghost"
                onClick={() => {
                  setSearchInput('');
                  setDirectoryId(null);
                }}
              >
                清除筛选条件
              </button>
            ) : (
              <button
                type="button"
                className="btn btn--primary"
                onClick={() => onNavigate({ name: 'filter', category: 'unclassified' })}
              >
                去筛选未分类
              </button>
            )
          }
        />
      ) : (
        <>
          <div className="trash-list">
            <div className="trash-list__head">
              <label className="checkbox-cell">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={allPageSelected}
                  onChange={togglePageSelection}
                  aria-label="全选当前页"
                />
              </label>
              <span>影片</span>
              <span className="trash-list__meta-head">时长 / 大小</span>
              <span className="trash-list__actions-head">操作</span>
            </div>
            {data.items.map((movie) => {
              const selected = selectedIds.has(movie.id);
              const busy = rowBusyId === movie.id;
              return (
                <div key={movie.id} className={`trash-row${selected ? ' is-selected' : ''}`}>
                  <label className="checkbox-cell">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={selected}
                      onChange={() => toggleSelect(movie.id)}
                      aria-label={`选择 ${movie.filename}`}
                    />
                  </label>
                  <div className="trash-row__movie">
                    <button
                      type="button"
                      className="trash-thumb"
                      onClick={() =>
                        setLightboxMovie({
                          movieId: movie.id,
                          filename: movie.filename,
                          size: movie.size,
                          duration: movie.duration,
                        })
                      }
                      aria-label={`查看 ${movie.filename} 的截图`}
                      title="查看截图"
                    >
                      {movie.thumb_url ? (
                        <img src={movie.thumb_url} alt="" loading="lazy" draggable={false} />
                      ) : (
                        <span className="trash-thumb__empty">
                          <IconImage size={20} />
                        </span>
                      )}
                    </button>
                    <div className="trash-row__info">
                      <div className="trash-row__filename" title={movie.path}>
                        {movie.filename}
                      </div>
                      <div className="trash-row__tags">
                        {movie.missing ? <span className="badge tone--danger">文件缺失</span> : null}
                        <span className={`badge tone ${SCREENSHOT_STATUS_TONE[movie.screenshot_status]}`}>
                          {SCREENSHOT_STATUS_LABELS[movie.screenshot_status]}
                        </span>
                        <span className="trash-row__path" title={movie.path}>
                          {movie.path}
                        </span>
                      </div>
                    </div>
                  </div>
                  <div className="trash-row__meta">
                    <span>{formatDuration(movie.duration)}</span>
                    <strong>{formatBytes(movie.size)}</strong>
                  </div>
                  <div className="trash-row__actions">
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      onClick={() =>
                        setVideoPreview({
                          id: movie.id,
                          filename: movie.filename,
                          size: movie.size,
                          duration: movie.duration,
                        })
                      }
                      disabled={movie.missing}
                      title="预览原片"
                    >
                      <IconPlay size={12} />
                      预览
                    </button>
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      onClick={() => void moveMovie(movie, 'keep')}
                      disabled={busy}
                    >
                      {busy ? <Spinner size={13} /> : null}
                      保留
                    </button>
                    <button
                      type="button"
                      className="btn btn--ghost btn--sm"
                      onClick={() => void moveMovie(movie, 'unclassified')}
                      disabled={busy}
                    >
                      移回未分类
                    </button>
                    <button
                      type="button"
                      className="btn btn--danger-outline btn--sm"
                      onClick={() => setPendingDeleteIds([movie.id])}
                      disabled={busy || movie.missing}
                      title={movie.missing ? '源文件缺失，无法删除' : '删除源文件（需二次确认）'}
                    >
                      删除
                    </button>
                  </div>
                </div>
              );
            })}
          </div>

          <div className="pagination">
            <div className="pagination__pages">
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setPage(1)}
                disabled={page <= 1}
              >
                首页
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setPage((current) => Math.max(1, current - 1))}
                disabled={page <= 1}
              >
                上一页
              </button>
              <span className="pagination__label">
                第 {page} / {Math.max(totalPages, 1)} 页
              </span>
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setPage((current) => Math.min(Math.max(totalPages, 1), current + 1))}
                disabled={page >= totalPages}
              >
                下一页
              </button>
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                onClick={() => setPage(Math.max(totalPages, 1))}
                disabled={page >= totalPages}
              >
                末页
              </button>
            </div>
            <label className="pagination__size">
              每页
              <select
                className="select-input"
                value={pageSize}
                onChange={(event) => {
                  setPageSize(Number(event.target.value));
                  setPage(1);
                  setSelectedIds(new Set());
                  setAllFilteredMeta(null);
                }}
              >
                <option value={12}>12</option>
                <option value={24}>24</option>
                <option value={48}>48</option>
                <option value={100}>100</option>
              </select>
              部
            </label>
          </div>
        </>
      )}

      <ConfirmDialog
        open={pendingDeleteIds !== null}
        title="确认删除源文件"
        danger
        busy={deleteSubmitting}
        confirmLabel={deleteSubmitting ? '正在提交…' : `永久删除（${confirmCount}）`}
        error={deleteError}
        onCancel={() => {
          if (deleteSubmitting) return;
          setPendingDeleteIds(null);
          setDeleteError(null);
        }}
        onConfirm={() => void submitDelete()}
        warning={
          <>
            将从磁盘<strong>永久删除 {confirmCount} 个源文件，删除后不可恢复！</strong>
            {confirmDeleteBytes !== null ? (
              <>
                {' '}
                预计释放磁盘空间 <strong>{formatBytes(confirmDeleteBytes)}</strong>。
              </>
            ) : null}
            <br />
            同时会清理对应的截图缓存；只删除文件，不会删除目录本身。
          </>
        }
      >
        <p>以下影片将被删除：</p>
        <ul className="confirm-content__list">
          {(pendingDeleteIds ?? []).slice(0, 8).map((id) => {
            const movie = data?.items.find((item) => item.id === id);
            return <li key={id}>{movie?.filename ?? `影片 #${id}`}</li>;
          })}
        </ul>
        {confirmCount > 8 ? <p className="muted">……以及另外 {confirmCount - 8} 部影片</p> : null}
      </ConfirmDialog>

      {lightboxMovie ? (
        <TrashScreenshotViewer
          movieId={lightboxMovie.movieId}
          filename={lightboxMovie.filename}
          onClose={() => setLightboxMovie(null)}
          onPreviewVideo={() =>
            setVideoPreview({
              id: lightboxMovie.movieId,
              filename: lightboxMovie.filename,
              size: lightboxMovie.size,
              duration: lightboxMovie.duration,
            })
          }
        />
      ) : null}

      <VideoPreviewModal
        open={videoPreview !== null}
        movieId={videoPreview?.id ?? null}
        filename={videoPreview?.filename ?? ''}
        size={videoPreview?.size}
        duration={videoPreview?.duration}
        onClose={() => setVideoPreview(null)}
      />
    </div>
  );
}
