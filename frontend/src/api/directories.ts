import { request, toQuery } from './client';
import type {
  DirectoryBatchCreateResponse,
  DirectoryBrowseResponse,
  DirectoryItem,
  DirectoryList,
} from '../types/api';

export const directoriesApi = {
  list(signal?: AbortSignal): Promise<DirectoryList> {
    return request<DirectoryList>('/directories', { signal });
  },
  browse(path?: string, signal?: AbortSignal): Promise<DirectoryBrowseResponse> {
    return request<DirectoryBrowseResponse>(`/directories/browse${toQuery({ path })}`, { signal });
  },
  create(payload: { path: string; name?: string; exclude_paths?: string[] }): Promise<DirectoryItem> {
    return request<DirectoryItem>('/directories', { method: 'POST', body: payload });
  },
  createBatch(
    items: Array<{ path: string; name?: string; exclude_paths?: string[] }>,
    autoScan = true,
  ): Promise<DirectoryBatchCreateResponse> {
    return request<DirectoryBatchCreateResponse>('/directories/batch', {
      method: 'POST',
      body: { items, auto_scan: autoScan },
    });
  },
  update(
    id: number,
    payload: { path?: string; name?: string; exclude_paths?: string[] },
  ): Promise<DirectoryItem> {
    return request<DirectoryItem>(`/directories/${id}`, { method: 'PATCH', body: payload });
  },
  remove(id: number): Promise<{ ok: boolean; removed_movies: number }> {
    return request<{ ok: boolean; removed_movies: number }>(`/directories/${id}`, {
      method: 'DELETE',
    });
  },
};
