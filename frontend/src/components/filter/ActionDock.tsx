import {
  IconChevronLeft,
  IconChevronRight,
  IconClose,
  IconKeep,
  IconSkip,
  IconSpinner,
  IconTrash,
  IconUndo,
} from '../Icons';
import type { Category, Counts, FilterCategory } from '../../types/api';

interface ActionDockProps {
  hasCurrent: boolean;
  /** 当前影片在本地会话中的绝对序号（0 基，含已裁剪历史）。 */
  position: number;
  skippedCount: number;
  counts: Counts | null;
  category: FilterCategory;
  inFlightCount: number;
  canPrev: boolean;
  canNext: boolean;
  canUndo: boolean;
  undoBusy?: boolean;
  lastUndoLabel?: string | null;
  folderMode?: boolean;
  folderTotal?: number;
  folderKeptCount?: number;
  folderRestCount?: number;
  folderLoading?: boolean;
  folderBusy?: boolean;
  onFolderKeepAll?: () => void;
  onFolderTrashRest?: () => void;
  onExitFolderMode?: () => void;
  onClassify: (target: Category) => void;
  onUndo: () => void;
  onPrev: () => void;
  onNext: () => void;
  onOpenShortcuts: () => void;
}

export function ActionDock({
  hasCurrent,
  position,
  skippedCount,
  counts,
  category,
  inFlightCount,
  canPrev,
  canNext,
  canUndo,
  undoBusy = false,
  lastUndoLabel,
  folderMode = false,
  folderTotal = 0,
  folderKeptCount = 0,
  folderRestCount = 0,
  folderLoading = false,
  folderBusy = false,
  onFolderKeepAll,
  onFolderTrashRest,
  onExitFolderMode,
  onClassify,
  onUndo,
  onPrev,
  onNext,
  onOpenShortcuts,
}: ActionDockProps) {
  const remaining = counts ? counts[category] : null;
  const processed = counts ? counts.keep + counts.trash : null;

  if (folderMode) {
    const allKept = folderTotal > 0 && folderRestCount === 0;
    const batchDisabled = !hasCurrent || folderLoading || folderBusy || folderTotal === 0;
    return (
      <div className="action-dock-wrap action-dock-wrap--batch">
        <div className="dock-progress dock-progress--batch" aria-live="polite">
          <span className="dock-batch-tag">同文件夹批量筛选</span>
          <span>共 {folderTotal} 部</span>
          <span className="dock-progress__sep" aria-hidden="true" />
          <span className="dock-batch-kept">已保留 {folderKeptCount} 部</span>
          <span className="dock-progress__sep" aria-hidden="true" />
          {folderTotal > 0 ? (
            folderRestCount > 0 ? (
              <span className="dock-batch-rest">其余 {folderRestCount} 部将标不保留</span>
            ) : (
              <span className="dock-batch-kept">已全部保留</span>
            )
          ) : (
            <span>正在读取目录…</span>
          )}
          {remaining !== null ? (
            <>
              <span className="dock-progress__sep" aria-hidden="true" />
              <span>队列剩余 {remaining}</span>
            </>
          ) : null}
          {inFlightCount > 0 || folderBusy ? (
            <span className="dock-progress__saving">
              <IconSpinner size={12} />
              保存中
            </span>
          ) : null}
        </div>

        <div className="action-dock action-dock--batch" role="toolbar" aria-label="同文件夹批量筛选操作">
          <button
            type="button"
            className="dock-nav"
            onClick={onPrev}
            disabled={!canPrev}
            aria-label="上一部（切换文件夹）"
            title="上一部（←）"
          >
            <IconChevronLeft size={20} />
          </button>

          <button
            type="button"
            className="dock-btn dock-btn--undo"
            onClick={onUndo}
            disabled={!canUndo || undoBusy}
            aria-keyshortcuts="Z"
            aria-label="撤回上一步操作"
            title={lastUndoLabel ? `撤回：${lastUndoLabel}（Z / Ctrl+Z）` : '撤回上一步（Z / Ctrl+Z）'}
          >
            {undoBusy ? <IconSpinner size={16} /> : <IconUndo size={16} />}
            <span>撤回</span>
          </button>

          <div className="dock-actions dock-actions--batch">
            <button
              type="button"
              className="dock-btn dock-btn--batch-keep"
              onClick={onFolderKeepAll}
              disabled={batchDisabled || allKept}
              aria-keyshortcuts="1"
              title="将本文件夹内所有影片全部标为保留（快捷键 1）"
            >
              <IconKeep size={17} />
              <span>{allKept ? '已全部保留' : '全部保留'}</span>
              <span className="dock-btn__count">{folderTotal}</span>
            </button>

            <button
              type="button"
              className="dock-btn dock-btn--batch-trash"
              onClick={onFolderTrashRest}
              disabled={batchDisabled || folderRestCount === 0}
              aria-keyshortcuts="2"
              title="将未勾选保留的其余影片标为不保留，弹窗二次确认，不会立即删除源文件（快捷键 2）"
            >
              <IconTrash size={17} />
              <span>其余标为不保留</span>
              <span className="dock-btn__count">{folderRestCount}</span>
            </button>

            <button
              type="button"
              className="dock-btn dock-btn--exit"
              onClick={onExitFolderMode}
              aria-keyshortcuts="F"
              title="退出同文件夹批量筛选，回到单部筛选（快捷键 F）"
            >
              <IconClose size={15} />
              <span>退出批量</span>
            </button>
          </div>

          <button
            type="button"
            className="dock-nav"
            onClick={onNext}
            disabled={!canNext}
            aria-label="下一部（切换文件夹）"
            title="下一部（→）"
          >
            <IconChevronRight size={20} />
          </button>
        </div>

        <button
          type="button"
          className="dock-shortcuts-hint"
          onClick={onOpenShortcuts}
          title="点击查看完整快捷键列表"
        >
          <span>右侧勾选 单独保留</span>
          <span>1 全部保留</span>
          <span>2 其余标不保留</span>
          <span>Z 撤回</span>
          <span>F 退出批量</span>
          <span className="dock-shortcuts-hint__more">? 全部快捷键</span>
        </button>
      </div>
    );
  }

  return (
    <div className="action-dock-wrap">
      <div className="dock-progress" aria-live="polite">
        <span className="dock-progress__index">
          第 <b>{Math.max(position + 1, 1)}</b> 部
        </span>
        {counts ? (
          <>
            <span className="dock-progress__sep" aria-hidden="true" />
            <span>已处理 {processed}</span>
            <span className="dock-progress__sep" aria-hidden="true" />
            <span className="dock-progress__remaining">剩余 {remaining}</span>
            <span className="dock-progress__sep" aria-hidden="true" />
            <span>保留 {counts.keep}</span>
            <span className="dock-progress__sep" aria-hidden="true" />
            <span>不保留 {counts.trash}</span>
          </>
        ) : null}
        {skippedCount > 0 ? (
          <>
            <span className="dock-progress__sep" aria-hidden="true" />
            <span>已跳过 {skippedCount}</span>
          </>
        ) : null}
        {inFlightCount > 0 ? (
          <span className="dock-progress__saving">
            <IconSpinner size={12} />
            保存中
          </span>
        ) : null}
      </div>

      <div className="action-dock" role="toolbar" aria-label="影片分类操作">
        <button
          type="button"
          className="dock-nav"
          onClick={onPrev}
          disabled={!canPrev}
          aria-label="上一部"
          title="上一部（←）"
        >
          <IconChevronLeft size={20} />
        </button>

        <button
          type="button"
          className="dock-btn dock-btn--undo"
          onClick={onUndo}
          disabled={!canUndo || undoBusy}
          aria-keyshortcuts="Z"
          aria-label="撤回上一步操作"
          title={lastUndoLabel ? `撤回：${lastUndoLabel}（Z / Ctrl+Z）` : '撤回上一步（Z / Ctrl+Z）'}
        >
          {undoBusy ? <IconSpinner size={16} /> : <IconUndo size={16} />}
          <span>撤回</span>
        </button>

        <div className="dock-actions">
          <button
            type="button"
            className="dock-btn dock-btn--keep"
            onClick={() => onClassify('keep')}
            disabled={!hasCurrent}
            aria-keyshortcuts="1"
            aria-label="保留（快捷键 1）"
            title="保留（主键盘 1 / 小键盘 1）"
          >
            <IconKeep size={17} />
            <span>保留</span>
          </button>
          <button
            type="button"
            className="dock-btn dock-btn--trash"
            onClick={() => onClassify('trash')}
            disabled={!hasCurrent}
            aria-keyshortcuts="2"
            aria-label="不保留（快捷键 2）"
            title="不保留（主键盘 2 / 小键盘 2）"
          >
            <IconTrash size={17} />
            <span>不保留</span>
          </button>
          <button
            type="button"
            className="dock-btn dock-btn--skip"
            onClick={() => onClassify('unclassified')}
            disabled={!hasCurrent}
            aria-keyshortcuts="3"
            aria-label="未分类 / 跳过（快捷键 3）"
            title="未分类 / 跳过（主键盘 3 / 小键盘 3）"
          >
            <IconSkip size={17} />
            <span>未分类</span>
          </button>
        </div>

        <button
          type="button"
          className="dock-nav"
          onClick={onNext}
          disabled={!canNext}
          aria-label="下一部"
          title="下一部（→）"
        >
          <IconChevronRight size={20} />
        </button>
      </div>

      <button
        type="button"
        className="dock-shortcuts-hint"
        onClick={onOpenShortcuts}
        title="点击查看完整快捷键列表"
      >
        <span>1 保留</span>
        <span>2 不保留</span>
        <span>3 跳过</span>
        <span>Z 撤回</span>
        <span>P 预览</span>
        <span>[ ] 调大小</span>
        <span className="dock-shortcuts-hint__more">? 全部快捷键</span>
      </button>
    </div>
  );
}
