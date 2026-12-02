import { request, toQuery } from './client';
import type {
  Category,
  CategoryUpdateResponse,
  FolderBatchResponse,
  FolderMoviesResponse,
  IdsResponse,
  MovieDetail,
  MoviePage,
  QueueResponse,
  RestoreCategoriesResponse,
  RestoreCategoryItem,
  ScreenshotFilter,
  ScreenshotsResponse,
  SortOption,
} from '../types/api';

export interface QueueParams {
  category: Category;
  limit?: number;
  after_id?: number | null;
  offset?: number;
  exclude_ids?: number[];
  prioritize?: boolean;
  directory_id?: number | null;
  screenshot_filter?: ScreenshotFilter;
  sort?: SortOption;
  q?: string;
}

export interface MovieListParams {
  category: Category;
  page?: number;
  page_size?: number;
  q?: string;
  directory_id?: number | null;
  sort?: SortOption | 'id_desc';
}

export const moviesApi = {
  queue(params: QueueParams, signal?: AbortSignal): Promise<QueueResponse> {
    return request<QueueResponse>('/movies/queue', { method: 'POST', body: params, signal });
  },
  list(params: MovieListParams, signal?: AbortSignal): Promise<MoviePage> {
    return request<MoviePage>(
      `/movies${toQuery({
        category: params.category,
        page: params.page,
        page_size: params.page_size,
        q: params.q,
        directory_id: params.directory_id ?? undefined,
        sort: params.sort,
      })}`,
      { signal },
    );
  },
  ids(
    params: {
      category: Category;
      q?: string;
      directory_id?: number | null;
      sort?: SortOption | 'id_desc';
    },
    signal?: AbortSignal,
  ): Promise<IdsResponse> {
    return request<IdsResponse>(
      `/movies/ids${toQuery({
        category: params.category,
        q: params.q,
        directory_id: params.directory_id ?? undefined,
        sort: params.sort,
      })}`,
      { signal },
    );
  },
  detail(id: number, signal?: AbortSignal): Promise<MovieDetail> {
    return request<MovieDetail>(`/movies/${id}`, { signal });
  },
  setCategory(id: number, category: Category): Promise<CategoryUpdateResponse> {
    return request<CategoryUpdateResponse>(`/movies/${id}/category`, {
      method: 'POST',
      body: { category },
    });
  },
  restoreCategories(items: RestoreCategoryItem[]): Promise<RestoreCategoriesResponse> {
    return request<RestoreCategoriesResponse>('/movies/restore-categories', {
      method: 'POST',
      body: { items },
    });
  },
  folder(id: number, signal?: AbortSignal): Promise<FolderMoviesResponse> {
    return request<FolderMoviesResponse>(`/movies/${id}/folder`, { signal });
  },
  classifyFolder(
    id: number,
    keepIds: number[],
    category: 'trash' | 'keep' = 'trash',
  ): Promise<FolderBatchResponse> {
    return request<FolderBatchResponse>(`/movies/${id}/folder-category`, {
      method: 'POST',
      body: { category, keep_ids: keepIds },
      headers: { 'X-Confirm-Folder': 'true' },
    });
  },
  screenshots(id: number, signal?: AbortSignal): Promise<ScreenshotsResponse> {
    return request<ScreenshotsResponse>(`/movies/${id}/screenshots`, { signal });
  },
  retryScreenshots(id: number): Promise<{ queued: boolean }> {
    return request<{ queued: boolean }>(`/movies/${id}/screenshots/retry`, { method: 'POST' });
  },
  regenerateScreenshots(id: number): Promise<{ queued: boolean }> {
    return request<{ queued: boolean }>(`/movies/${id}/screenshots/regenerate`, { method: 'POST' });
  },
  videoUrl(id: number, options?: { transcode?: boolean; start?: number }): string {
    const query = toQuery({
      transcode: options?.transcode ? 'true' : undefined,
      start: options?.start && options.start > 0 ? Math.floor(options.start) : undefined,
    });
    return `/api/media/video/${id}${query}`;
  },
};
