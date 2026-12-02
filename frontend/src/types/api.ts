/** 与后端 API 严格对应的类型定义。 */

export type Category = 'unclassified' | 'keep' | 'trash';

/** 筛选页面支持的两个分类视图（不保留走独立页面）。 */
export type FilterCategory = Exclude<Category, 'trash'>;

export type ScreenshotStatus = 'pending' | 'running' | 'partial' | 'ready' | 'failed';
export type ScreenshotFilter = 'all' | 'ready' | 'incomplete' | 'failed';
export type SortOption =
  | 'ready_first'
  | 'size_desc'
  | 'size_asc'
  | 'duration_desc'
  | 'duration_asc'
  | 'folder_asc'
  | 'newest';

export interface Counts {
  total: number;
  unclassified: number;
  keep: number;
  trash: number;
  missing: number;
}

export interface Screenshot {
  index: number;
  url: string;
  width: number;
  height: number;
}

export interface MovieSummary {
  id: number;
  filename: string;
  path: string;
  size: number;
  duration: number;
  category: Category;
  missing: boolean;
  screenshot_status: ScreenshotStatus;
  screenshot_count: number;
  screenshot_expected: number;
  screenshot_error: string | null;
  thumb_url: string | null;
  created_at: string;
  classified_at: string | null;
}

export interface MovieDetail extends MovieSummary {
  screenshots: Screenshot[];
}

export interface QueueResponse {
  items: MovieDetail[];
  has_more: boolean;
  next_cursor: number | null;
  counts: Counts;
  category: Category;
}

export interface ScreenshotsResponse {
  movie_id: number;
  filename: string;
  status: ScreenshotStatus;
  error: string | null;
  expected: number;
  generated: number;
  duration: number;
  screenshots: Screenshot[];
}

export interface CategoryUpdateResponse {
  movie_id: number;
  category: Category;
  updated_at: string;
  counts: Counts;
}

export interface RestoreCategoryItem {
  movie_id: number;
  category: Category;
}

export interface RestoreCategoriesResponse {
  restored: number;
  counts: Counts;
}

export interface MoviePage {
  items: MovieSummary[];
  total: number;
  total_bytes?: number;
  page: number;
  page_size: number;
  total_pages: number;
  counts: Counts;
}

export interface IdsResponse {
  ids: number[];
  total: number;
  total_bytes?: number;
}

export interface FolderMoviesResponse {
  folder: string;
  items: MovieSummary[];
  total: number;
}

export interface FolderBatchResponse {
  folder: string;
  affected: number;
  kept: number;
  category: Category;
  previous?: RestoreCategoryItem[];
  counts: Counts;
}

export interface ScreenshotStats {
  pending: number;
  running: number;
  partial: number;
  ready: number;
  failed: number;
}

export interface CacheInfo {
  images: number;
  movies: number;
  bytes: number;
  limit_bytes: number;
  screenshot_dir?: string;
  default_screenshot_dir?: string;
  is_custom_dir?: boolean;
}

export interface ScreenshotDirResult {
  screenshot_dir: string;
  default_screenshot_dir: string;
  is_custom_dir: boolean;
  migrated_images: number;
  migrated_movies: number;
  unchanged?: boolean;
}

export interface ScanStatus {
  running: boolean;
  phase: string;
  job_id: number | null;
  mode: string | null;
  started_at: string | null;
  finished_at: string | null;
  scanned: number;
  added: number;
  updated: number;
  missing: number;
  current_path: string | null;
  error: string | null;
  auto_enabled: boolean;
  scan_interval_minutes: number;
  next_scan_at: string | null;
}

export interface DeleteInfo {
  active_job_id: number | null;
}

export interface HardwareInfo {
  cpu_count: number;
  effective_cpus: number;
  memory_gb: number | null;
  gpu_hint: string | null;
  max_concurrency: number;
  recommended_concurrency: number;
  webp_supported?: boolean;
}

export interface Stats {
  version: string;
  counts: Counts;
  directories_count?: number;
  screenshots_paused?: boolean;
  trash_bytes?: number;
  screenshots: ScreenshotStats;
  cache: CacheInfo;
  scan: Partial<ScanStatus>;
  delete: DeleteInfo;
  media_root: string;
  ffmpeg_ok: boolean;
  hardware?: HardwareInfo;
}

export interface AppSettings {
  display_size: number;
  screenshot_count: number;
  screenshot_quality: number;
  screenshot_concurrency: number;
  prefetch_count: number;
  auto_scan_enabled: boolean;
  scan_interval_minutes: number;
  scan_on_startup: boolean;
  screenshots_paused: boolean;
  cache_limit_gb: number;
  exclude_dir_names: string[];
  hardware?: HardwareInfo;
}

export type SettingsPatch = Partial<Omit<AppSettings, 'hardware'>>;

export interface DirectoryItem {
  id: number;
  name: string;
  path: string;
  exists: boolean;
  readable: boolean;
  writable: boolean;
  permission_hint: string | null;
  exclude_paths: string[];
  file_count: number;
  created_at: string;
}

export interface DirectoryList {
  items: DirectoryItem[];
  media_root: string;
}

export interface DirectoryBrowseEntry {
  name: string;
  path: string;
  readable: boolean;
  writable: boolean;
  already_added: boolean;
  overlap_with: string | null;
  has_children: boolean;
}

export interface DirectoryBrowseResponse {
  media_root: string;
  current_path: string;
  parent_path: string | null;
  readable: boolean;
  writable: boolean;
  permission_hint: string | null;
  direct_video_count?: number;
  current_already_added?: boolean;
  current_overlap_with?: string | null;
  breadcrumbs: { name: string; path: string }[];
  items: DirectoryBrowseEntry[];
}

export interface DirectoryBatchCreateResponse {
  created: DirectoryItem[];
  skipped: Array<{ path: string; reason: string }>;
  scan_started: boolean;
}

export interface LoginResponse {
  authenticated: boolean;
  version: string;
}

export interface SessionInfo {
  authenticated: boolean;
  auth_required?: boolean;
  desktop_mode?: boolean;
  version?: string;
}

export interface HealthInfo {
  ok: boolean;
  version: string;
  ffmpeg: boolean;
}

export interface CacheClearResult {
  deleted_images: number;
  deleted_movies: number;
}

export interface ScanStartResponse {
  job_id?: number;
  status: string;
}

export type DeleteJobStatus = 'queued' | 'running' | 'completed' | 'partial' | 'failed';

export interface DeleteJob {
  id: number;
  status: DeleteJobStatus;
  total: number;
  processed: number;
  succeeded: number;
  failed: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
}

export interface DeleteItem {
  id: number;
  movie_id: number;
  filename: string;
  path: string;
  status: string;
  error: string | null;
  finished_at: string | null;
}

export interface DeleteItemsPage {
  items: DeleteItem[];
  total: number;
  page: number;
  page_size: number;
}
