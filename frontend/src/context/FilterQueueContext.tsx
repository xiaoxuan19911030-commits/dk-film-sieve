import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import { errorMessage, isAbortError } from '../api/client';
import { moviesApi } from '../api/movies';
import type {
  Category,
  Counts,
  FilterCategory,
  MovieDetail,
  RestoreCategoryItem,
  ScreenshotFilter,
  SortOption,
} from '../types/api';
import { useToast } from './ToastContext';

export interface QueueFilters {
  directory_id: number | null;
  screenshot_filter: ScreenshotFilter;
  sort: SortOption;
  q: string;
}

export const DEFAULT_QUEUE_FILTERS: QueueFilters = {
  directory_id: null,
  screenshot_filter: 'all',
  sort: 'ready_first',
  q: '',
};

export const QUEUE_BATCH_SIZE = 12;
/** 距离本地队列末尾还剩多少部时提前拉取下一批。 */
const PREFETCH_AHEAD = 4;
/** 已消费的历史影片最多保留多少部用于“上一部”回看，避免长时间使用后内存持续增长。 */
const HISTORY_LIMIT = 80;
/** 首次加载时因影片已被跳过而整批过滤掉时，最多连续补拉的批次数。 */
const MAX_EMPTY_BATCHES = 8;
/** 一键撤回历史栈上限。 */
const UNDO_LIMIT = 30;

interface PendingEffect {
  from: Category;
  to: Category;
}

export type UndoEntry =
  | {
      kind: 'single';
      sessionCategory: FilterCategory;
      movieId: number;
      filename: string;
      from: Category;
      to: Category;
      wasSkip: boolean;
      label: string;
    }
  | {
      kind: 'folder';
      sessionCategory: FilterCategory;
      items: RestoreCategoryItem[];
      label: string;
    };

interface Session {
  category: FilterCategory;
  items: MovieDetail[];
  /** 已从队首裁剪掉的历史影片数量（用于序号展示）。 */
  dropped: number;
  index: number;
  hasMore: boolean;
  cursor: number | null;
  counts: Counts | null;
  loaded: boolean;
  loading: boolean;
  loadingMore: boolean;
  error: string | null;
  pending: Map<number, PendingEffect>;
  /** 本次会话中点了“跳过/未分类”但未写库的影片，避免刷新队列后再次出现。 */
  skipped: Set<number>;
  skippedCount: number;
  loadToken: number;
}

function createSession(category: FilterCategory): Session {
  return {
    category,
    items: [],
    dropped: 0,
    index: 0,
    hasMore: true,
    cursor: null,
    counts: null,
    loaded: false,
    loading: false,
    loadingMore: false,
    error: null,
    pending: new Map(),
    skipped: new Set(),
    skippedCount: 0,
    loadToken: 0,
  };
}

function lastId(items: MovieDetail[]): number | null {
  return items.length > 0 ? items[items.length - 1].id : null;
}

function dedupe(items: MovieDetail[]): MovieDetail[] {
  const seen = new Set<number>();
  const result: MovieDetail[] = [];
  for (const item of items) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    result.push(item);
  }
  return result;
}

function adjustCounts(
  counts: Counts | null,
  from: Category,
  to: Category,
  sign: 1 | -1,
): Counts | null {
  if (!counts || from === to) return counts;
  const next: Counts = { ...counts };
  next[from] = Math.max(0, next[from] - sign);
  next[to] = Math.max(0, next[to] + sign);
  return next;
}

const CATEGORY_TEXT: Record<Category, string> = {
  keep: '保留',
  trash: '不保留',
  unclassified: '未分类',
};

export interface FilterQueueSnapshot {
  category: FilterCategory;
  items: MovieDetail[];
  index: number;
  dropped: number;
  skippedCount: number;
  hasMore: boolean;
  counts: Counts | null;
  loaded: boolean;
  loading: boolean;
  loadingMore: boolean;
  error: string | null;
}

export interface FilterQueueActions {
  activate: (category: FilterCategory) => void;
  classify: (target: Category) => void;
  next: () => void;
  previous: () => void;
  refresh: () => void;
  retryLoad: () => void;
  setFilters: (patch: Partial<QueueFilters>) => void;
  undo: () => Promise<void>;
  pushFolderUndo: (label: string, items: RestoreCategoryItem[]) => void;
}

export interface FilterQueueContextValue {
  activeCategory: FilterCategory;
  session: FilterQueueSnapshot;
  current: MovieDetail | null;
  counts: Counts | null;
  filters: QueueFilters;
  inFlightCount: number;
  canUndo: boolean;
  lastUndoLabel: string | null;
  undoBusy: boolean;
  actions: FilterQueueActions;
}

const FilterQueueContext = createContext<FilterQueueContextValue | null>(null);

export function FilterQueueProvider({ children }: { children: ReactNode }) {
  const toast = useToast();
  const sessionsRef = useRef<Record<FilterCategory, Session>>({
    unclassified: createSession('unclassified'),
    keep: createSession('keep'),
  });
  const [activeCategory, setActiveCategory] = useState<FilterCategory>('unclassified');
  const activeCategoryRef = useRef<FilterCategory>('unclassified');
  const [filters, setFiltersState] = useState<QueueFilters>(DEFAULT_QUEUE_FILTERS);
  const filtersRef = useRef<QueueFilters>(DEFAULT_QUEUE_FILTERS);
  const undoStackRef = useRef<UndoEntry[]>([]);
  const undoBusyRef = useRef(false);
  const [undoBusy, setUndoBusy] = useState(false);
  const [version, setVersion] = useState(0);
  const bump = useCallback(() => setVersion((value) => value + 1), []);
  const seqRef = useRef(0);
  const inFlightRef = useRef<Map<number, number>>(new Map());

  const pushUndo = useCallback(
    (entry: UndoEntry) => {
      const stack = undoStackRef.current;
      stack.push(entry);
      if (stack.length > UNDO_LIMIT) {
        stack.splice(0, stack.length - UNDO_LIMIT);
      }
      bump();
    },
    [bump],
  );

  const removeUndoForMovie = useCallback((movieId: number) => {
    const stack = undoStackRef.current;
    for (let i = stack.length - 1; i >= 0; i -= 1) {
      const entry = stack[i];
      if (entry.kind === 'single' && entry.movieId === movieId) {
        stack.splice(i, 1);
        break;
      }
    }
  }, []);

  const requestBatch = useCallback(
    (
      category: FilterCategory,
      options: { offset?: number; excludeIds?: number[] } = {},
    ) =>
      moviesApi.queue({
        category,
        limit: QUEUE_BATCH_SIZE,
        offset: options.offset ?? 0,
        exclude_ids: options.excludeIds && options.excludeIds.length > 0 ? options.excludeIds : undefined,
        prioritize: true,
        directory_id: filtersRef.current.directory_id,
        screenshot_filter: filtersRef.current.screenshot_filter,
        sort: filtersRef.current.sort,
        q: filtersRef.current.q.trim() || undefined,
      }),
    [],
  );

  /**
   * 裁剪队首已消费的历史（保留最近 HISTORY_LIMIT 部用于回看），同步修正 index / dropped。
   */
  const trimHistory = useCallback((session: Session) => {
    const excess = session.index - HISTORY_LIMIT;
    if (excess <= 0) return;
    let drop = 0;
    while (drop < excess && drop < session.items.length) {
      const item = session.items[drop];
      if (!item || inFlightRef.current.has(item.id)) break;
      drop += 1;
    }
    if (drop > 0) {
      session.items.splice(0, drop);
      session.index -= drop;
      session.dropped += drop;
    }
  }, []);

  const loadFirst = useCallback(
    async (category: FilterCategory, options: { force?: boolean; activate?: boolean } = {}) => {
      const session = sessionsRef.current[category];
      if (session.loading) return;
      if (!options.force && session.loaded) {
        if (options.activate !== false) {
          activeCategoryRef.current = category;
          setActiveCategory(category);
          bump();
        }
        return;
      }

      const token = ++session.loadToken;
      session.loading = true;
      session.error = null;
      if (options.force) {
        session.items = [];
        session.dropped = 0;
        session.index = 0;
        session.hasMore = true;
        session.cursor = null;
        session.loaded = false;
      }
      if (options.activate !== false) {
        activeCategoryRef.current = category;
        setActiveCategory(category);
      }
      bump();

      try {
        const collected: MovieDetail[] = [];
        let hasMore = true;
        let counts: Counts | null = null;
        const excludeSet = new Set<number>(session.skipped);
        let offset = 0;
        for (let attempt = 0; attempt < MAX_EMPTY_BATCHES; attempt += 1) {
          const response = await requestBatch(category, {
            offset,
            excludeIds: [...excludeSet].slice(0, 1900),
          });
          if (session.loadToken !== token) return;
          counts = response.counts;
          hasMore = response.has_more;
          for (const item of response.items) {
            if (!session.skipped.has(item.id)) collected.push(item);
            excludeSet.add(item.id);
          }
          if (excludeSet.size >= 1900) {
            offset += response.items.length;
          }
          if (collected.length > 0 || !hasMore || response.items.length === 0) break;
        }
        session.items = dedupe(collected);
        session.index = 0;
        session.hasMore = hasMore;
        session.cursor = lastId(session.items);
        if (session.pending.size === 0 && counts) session.counts = counts;
        session.loaded = true;
      } catch (error) {
        if (isAbortError(error) || session.loadToken !== token) return;
        session.loaded = false;
        session.error = errorMessage(error, '加载筛选队列失败');
      } finally {
        if (session.loadToken === token) {
          session.loading = false;
          bump();
        }
      }
    },
    [bump, requestBatch],
  );

  const loadMore = useCallback(
    async (category: FilterCategory) => {
      const session = sessionsRef.current[category];
      if (session.loading || session.loadingMore || !session.loaded || !session.hasMore) return;
      const token = session.loadToken;
      session.loadingMore = true;
      bump();
      try {
        // 对于“未分类”视图，已分类的影片会从后端 category='unclassified' 消失，
        // 所以必须传当前仍在本地队列中且尚未被分类移出的 ID + 已跳过 ID 作为 exclude_ids，offset=0；
        // 而在“保留”视图，大多数通过“跳过/浏览”留在原地，直接用 totalOffset 翻页。
        const useExcludePagination = category === 'unclassified';
        const excludeIds = useExcludePagination
          ? Array.from(
              new Set([
                ...session.items
                  .filter((item) => item.category === category)
                  .map((item) => item.id),
                ...session.skipped,
              ]),
            ).slice(0, 1900)
          : undefined;
        const offset = useExcludePagination
          ? 0
          : session.items.filter((item) => item.category === category).length + session.dropped;

        const response = await requestBatch(category, { offset, excludeIds });
        if (session.loadToken !== token) return;
        const known = new Set(session.items.map((item) => item.id));
        const fresh = response.items.filter(
          (item) => !known.has(item.id) && !session.skipped.has(item.id),
        );
        session.items = [...session.items, ...fresh];
        session.hasMore = response.has_more;
        session.cursor = lastId(session.items) ?? session.cursor;
        if (session.pending.size === 0) session.counts = response.counts;
      } catch (error) {
        if (!isAbortError(error) && session.loadToken === token) {
          toast.error(`加载更多影片失败：${errorMessage(error)}`);
        }
      } finally {
        if (session.loadToken === token) {
          session.loadingMore = false;
          bump();
        }
      }
    },
    [bump, requestBatch, toast],
  );

  const activate = useCallback(
    (category: FilterCategory) => {
      const session = sessionsRef.current[category];
      activeCategoryRef.current = category;
      setActiveCategory(category);
      if (!session.loaded && !session.loading && !session.error) {
        void loadFirst(category);
      } else {
        bump();
      }
    },
    [bump, loadFirst],
  );

  const refresh = useCallback(() => {
    void loadFirst(activeCategoryRef.current, { force: true });
  }, [loadFirst]);

  const setFilters = useCallback(
    (patch: Partial<QueueFilters>) => {
      const next = { ...filtersRef.current, ...patch };
      if (
        next.directory_id === filtersRef.current.directory_id &&
        next.screenshot_filter === filtersRef.current.screenshot_filter &&
        next.sort === filtersRef.current.sort &&
        next.q === filtersRef.current.q
      ) {
        return;
      }
      filtersRef.current = next;
      setFiltersState(next);
      sessionsRef.current = {
        unclassified: createSession('unclassified'),
        keep: createSession('keep'),
      };
      void loadFirst(activeCategoryRef.current, { force: true, activate: false });
    },
    [loadFirst],
  );

  /**
   * 核心：同步读取当前影片 → 同步推进本地队列 → 乐观更新计数 → 异步保存。
   */
  const classify = useCallback(
    (target: Category) => {
      const category = activeCategoryRef.current;
      const session = sessionsRef.current[category];
      const currentIndex = session.index;
      const movie = session.items[currentIndex];
      if (!movie) return;
      const movieId = movie.id;
      if (inFlightRef.current.has(movieId)) return;

      const from = movie.category;

      if (from === target) {
        if (!session.skipped.has(movieId)) {
          session.skipped.add(movieId);
          session.skippedCount += 1;
        }
        session.index = currentIndex + 1;
        trimHistory(session);
        pushUndo({
          kind: 'single',
          sessionCategory: category,
          movieId,
          filename: movie.filename,
          from,
          to: target,
          wasSkip: true,
          label: `跳过 · ${movie.filename}`,
        });
        if (session.index >= session.items.length - PREFETCH_AHEAD) void loadMore(category);
        return;
      }

      const seq = ++seqRef.current;
      inFlightRef.current.set(movieId, seq);
      session.pending.set(seq, { from, to: target });
      session.counts = adjustCounts(session.counts, from, target, 1);
      session.items[currentIndex] = { ...movie, category: target };
      session.index = currentIndex + 1;
      trimHistory(session);
      pushUndo({
        kind: 'single',
        sessionCategory: category,
        movieId,
        filename: movie.filename,
        from,
        to: target,
        wasSkip: false,
        label: `${CATEGORY_TEXT[target]} · ${movie.filename}`,
      });
      if (session.index >= session.items.length - PREFETCH_AHEAD) void loadMore(category);

      void (async () => {
        try {
          const response = await moviesApi.setCategory(movieId, target);
          const latest = sessionsRef.current[category];
          latest.pending.delete(seq);
          const index = latest.items.findIndex((item) => item.id === movieId);
          if (index >= 0) {
            latest.items[index] = { ...latest.items[index], category: response.category };
          }
          if (latest.pending.size === 0) latest.counts = response.counts;
          bump();
        } catch (error) {
          const latest = sessionsRef.current[category];
          latest.pending.delete(seq);
          removeUndoForMovie(movieId);
          latest.counts = adjustCounts(latest.counts, target, from, 1);
          const index = latest.items.findIndex((item) => item.id === movieId);
          if (index >= 0) {
            latest.items[index] = { ...latest.items[index], category: from };
            if (latest.index > index) latest.index = index;
          }
          bump();
          toast.error(`保存失败：${errorMessage(error, '网络异常')}，影片已恢复到队列`);
        } finally {
          inFlightRef.current.delete(movieId);
          bump();
        }
      })();
    },
    [bump, loadMore, pushUndo, removeUndoForMovie, toast, trimHistory],
  );

  const pushFolderUndo = useCallback(
    (label: string, items: RestoreCategoryItem[]) => {
      if (items.length === 0) return;
      pushUndo({
        kind: 'folder',
        sessionCategory: activeCategoryRef.current,
        items,
        label,
      });
    },
    [pushUndo],
  );

  const undo = useCallback(async () => {
    if (undoBusyRef.current) return;
    const entry = undoStackRef.current[undoStackRef.current.length - 1];
    if (!entry) return;

    if (entry.kind === 'single') {
      if (inFlightRef.current.has(entry.movieId)) {
        toast.info('上一部正在保存中，请稍候半秒再撤回');
        return;
      }
      undoStackRef.current.pop();
      const session = sessionsRef.current[entry.sessionCategory];
      if (activeCategoryRef.current !== entry.sessionCategory) {
        activeCategoryRef.current = entry.sessionCategory;
        setActiveCategory(entry.sessionCategory);
      }

      if (entry.wasSkip) {
        if (session.skipped.delete(entry.movieId)) {
          session.skippedCount = Math.max(0, session.skippedCount - 1);
        }
        const idx = session.items.findIndex((item) => item.id === entry.movieId);
        if (idx >= 0) {
          session.index = idx;
          bump();
          toast.info(`已撤回跳过：${entry.filename}`);
          return;
        }
      }

      undoBusyRef.current = true;
      setUndoBusy(true);
      try {
        const res = await moviesApi.setCategory(entry.movieId, entry.from);
        const idx = session.items.findIndex((item) => item.id === entry.movieId);
        if (idx >= 0) {
          session.items[idx] = { ...session.items[idx], category: res.category };
          session.index = idx;
        } else {
          const detail = await moviesApi.detail(entry.movieId);
          const insertAt = Math.min(session.index, session.items.length);
          session.items.splice(insertAt, 0, detail);
          session.index = insertAt;
        }
        session.counts = res.counts;
        toast.success(`已撤回「${CATEGORY_TEXT[entry.to]}」：${entry.filename}`);
      } catch (error) {
        undoStackRef.current.push(entry);
        toast.error(`撤回失败：${errorMessage(error)}`);
      } finally {
        undoBusyRef.current = false;
        setUndoBusy(false);
        bump();
      }
      return;
    }

    // 整文件夹批量撤回
    undoStackRef.current.pop();
    undoBusyRef.current = true;
    setUndoBusy(true);
    try {
      const res = await moviesApi.restoreCategories(entry.items);
      const session = sessionsRef.current[entry.sessionCategory];
      session.counts = res.counts;
      toast.success(`已撤回整文件夹操作（恢复 ${res.restored} 部）`);
      void loadFirst(entry.sessionCategory, { force: true, activate: true });
    } catch (error) {
      undoStackRef.current.push(entry);
      toast.error(`撤回失败：${errorMessage(error)}`);
    } finally {
      undoBusyRef.current = false;
      setUndoBusy(false);
      bump();
    }
  }, [bump, loadFirst, toast]);

  const next = useCallback(() => {
    const session = sessionsRef.current[activeCategoryRef.current];
    if (session.index >= session.items.length) {
      if (session.hasMore) void loadMore(session.category);
      return;
    }
    session.index = Math.min(session.index + 1, session.items.length);
    trimHistory(session);
    bump();
    if (session.index >= session.items.length - PREFETCH_AHEAD) void loadMore(session.category);
  }, [bump, loadMore, trimHistory]);

  const previous = useCallback(() => {
    const session = sessionsRef.current[activeCategoryRef.current];
    if (session.index > 0) {
      session.index -= 1;
      bump();
    }
  }, [bump]);

  // 接近队尾时自动预取下一批。
  useEffect(() => {
    const session = sessionsRef.current[activeCategoryRef.current];
    if (!session.loaded || session.loading || !session.hasMore) return;
    if (session.index >= session.items.length - PREFETCH_AHEAD) {
      void loadMore(session.category);
    }
  }, [version, loadMore]);

  const session = sessionsRef.current[activeCategory];
  const current = session.items[session.index] ?? null;
  const lastUndo = undoStackRef.current[undoStackRef.current.length - 1] ?? null;
  const snapshot: FilterQueueSnapshot = {
    category: session.category,
    items: session.items,
    index: session.index,
    dropped: session.dropped,
    skippedCount: session.skippedCount,
    hasMore: session.hasMore,
    counts: session.counts,
    loaded: session.loaded,
    loading: session.loading,
    loadingMore: session.loadingMore,
    error: session.error,
  };

  const value: FilterQueueContextValue = {
    activeCategory,
    session: snapshot,
    current,
    counts: session.counts,
    filters,
    inFlightCount: inFlightRef.current.size,
    canUndo: lastUndo !== null,
    lastUndoLabel: lastUndo?.label ?? null,
    undoBusy,
    actions: {
      activate,
      classify,
      next,
      previous,
      refresh,
      retryLoad: refresh,
      setFilters,
      undo,
      pushFolderUndo,
    },
  };

  return <FilterQueueContext.Provider value={value}>{children}</FilterQueueContext.Provider>;
}

export function useFilterQueue(): FilterQueueContextValue {
  const context = useContext(FilterQueueContext);
  if (!context) {
    throw new Error('useFilterQueue 必须在 FilterQueueProvider 中使用');
  }
  return context;
}
