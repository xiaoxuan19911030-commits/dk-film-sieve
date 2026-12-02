/** 桌面端原生窗口（pywebview）桥接封装；网页浏览器/Docker 环境下安全降级为无能力。 */

interface DesktopPyWebViewApi {
  pick_folders?: () => Promise<string[]>;
  pick_folder?: () => Promise<string>;
  open_in_explorer?: (path: string) => Promise<boolean>;
}

declare global {
  interface Window {
    pywebview?: {
      api?: DesktopPyWebViewApi;
    };
  }
}

export function hasNativeFolderPicker(): boolean {
  return typeof window !== 'undefined' && typeof window.pywebview?.api?.pick_folders === 'function';
}

export async function pickNativeFolders(): Promise<string[]> {
  const fn = window.pywebview?.api?.pick_folders;
  if (typeof fn !== 'function') return [];
  const result = await fn();
  return Array.isArray(result) ? result.filter((item): item is string => typeof item === 'string' && item.trim().length > 0) : [];
}

export async function pickNativeFolder(): Promise<string | null> {
  const singleFn = window.pywebview?.api?.pick_folder;
  if (typeof singleFn === 'function') {
    const result = await singleFn();
    return typeof result === 'string' && result.trim().length > 0 ? result.trim() : null;
  }
  const list = await pickNativeFolders();
  return list[0] ?? null;
}

export function hasExplorerOpener(): boolean {
  return typeof window !== 'undefined' && typeof window.pywebview?.api?.open_in_explorer === 'function';
}

export async function openFolderInExplorer(path: string): Promise<boolean> {
  const fn = window.pywebview?.api?.open_in_explorer;
  if (typeof fn !== 'function' || !path) return false;
  return Boolean(await fn(path));
}

export function folderBasename(path: string): string {
  const cleaned = path.replace(/[\\/]+$/, '');
  if (!cleaned) return path;
  const parts = cleaned.split(/[\\/]/).filter(Boolean);
  return parts[parts.length - 1] || cleaned;
}
