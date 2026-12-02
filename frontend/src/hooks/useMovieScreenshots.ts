import { useCallback, useEffect, useRef, useState } from 'react';
import { errorMessage, isAbortError } from '../api/client';
import { moviesApi } from '../api/movies';
import type { Screenshot, ScreenshotStatus } from '../types/api';
import { useToast } from '../context/ToastContext';

const POLL_INTERVAL_MS = 1600;

export interface ScreenshotSeed {
  screenshots: Screenshot[];
  status: ScreenshotStatus;
  error: string | null;
  expected: number;
  generated: number;
}

export interface MovieScreenshotsState {
  movieId: number | null;
  screenshots: Screenshot[];
  status: ScreenshotStatus;
  error: string | null;
  expected: number;
  generated: number;
  loading: boolean;
  retrying: boolean;
  pollError: string | null;
}

const EMPTY_STATE: MovieScreenshotsState = {
  movieId: null,
  screenshots: [],
  status: 'pending',
  error: null,
  expected: 0,
  generated: 0,
  loading: false,
  retrying: false,
  pollError: null,
};

/**
 * 拉取 /api/movies/{id}/screenshots 并在截图生成中轮询、渐进展示。
 * 严格处理切换影片时的响应竞态（取消旧请求 / 丢弃旧响应）。
 */
export function useMovieScreenshots(
  movieId: number | null,
  seed: ScreenshotSeed | null,
  options: { poll?: boolean } = {},
): {
  state: MovieScreenshotsState;
  retry: () => void;
  reload: () => void;
} {
  const toast = useToast();
  const poll = options.poll !== false;
  const [state, setState] = useState<MovieScreenshotsState>(EMPTY_STATE);
  const seedRef = useRef<ScreenshotSeed | null>(seed);
  seedRef.current = seed;
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    if (movieId === null) {
      setState(EMPTY_STATE);
      return;
    }
    const initial = seedRef.current;
    const abortController = new AbortController();
    let cancelled = false;
    let timer: number | undefined;

    setState({
      movieId,
      screenshots: initial?.screenshots ?? [],
      status: initial?.status ?? 'pending',
      error: initial?.error ?? null,
      expected: initial?.expected ?? 0,
      generated: initial?.generated ?? initial?.screenshots.length ?? 0,
      loading: true,
      retrying: false,
      pollError: null,
    });

    const scheduleNext = (delay: number) => {
      if (cancelled) return;
      timer = window.setTimeout(() => void load(true), delay);
    };

    const load = async (isPoll: boolean) => {
      if (cancelled) return;
      try {
        const response = await moviesApi.screenshots(movieId, abortController.signal);
        if (cancelled) return;
        setState({
          movieId,
          screenshots: response.screenshots,
          status: response.status,
          error: response.error,
          expected: response.expected,
          generated: response.generated,
          loading: false,
          retrying: false,
          pollError: null,
        });
        if (poll && response.status !== 'ready' && response.status !== 'failed') {
          scheduleNext(POLL_INTERVAL_MS);
        }
      } catch (error) {
        if (cancelled || isAbortError(error)) return;
        const message = errorMessage(error, '获取截图信息失败');
        setState((prev) =>
          prev.movieId === movieId
            ? { ...prev, loading: false, retrying: false, pollError: message }
            : { ...EMPTY_STATE, movieId, loading: false, pollError: message },
        );
        if (isPoll) {
          // 轮询遇到临时错误时继续重试，避免状态卡死。
          scheduleNext(POLL_INTERVAL_MS * 2);
        }
      }
    };

    void load(false);

    return () => {
      cancelled = true;
      abortController.abort();
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [movieId, reloadToken, poll]);

  const retry = useCallback(() => {
    if (movieId === null) return;
    setState((prev) => (prev.movieId === movieId ? { ...prev, retrying: true } : prev));
    moviesApi
      .retryScreenshots(movieId)
      .then(() => {
        toast.info('已重新请求生成截图');
        setReloadToken((token) => token + 1);
      })
      .catch((error: unknown) => {
        toast.error(`重试截图失败：${errorMessage(error)}`);
        setState((prev) =>
          prev.movieId === movieId ? { ...prev, retrying: false } : prev,
        );
      });
  }, [movieId, toast]);

  const reload = useCallback(() => {
    setReloadToken((token) => token + 1);
  }, []);

  // 切片的瞬间用新影片的 seed 数据占位，避免先闪现上一部影片的截图。
  let effectiveState: MovieScreenshotsState;
  if (movieId === null) {
    effectiveState = EMPTY_STATE;
  } else if (state.movieId === movieId) {
    effectiveState = state;
  } else {
    effectiveState = {
      movieId,
      screenshots: seed?.screenshots ?? [],
      status: seed?.status ?? 'pending',
      error: seed?.error ?? null,
      expected: seed?.expected ?? 0,
      generated: seed?.generated ?? 0,
      loading: true,
      retrying: false,
      pollError: null,
    };
  }

  return { state: effectiveState, retry, reload };
}
