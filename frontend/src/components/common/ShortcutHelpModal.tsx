import { Modal } from './Modal';

interface ShortcutHelpModalProps {
  open: boolean;
  onClose: () => void;
}

const GROUPS = [
  {
    title: '快速筛选',
    items: [
      { keys: ['1', '小键盘 1'], desc: '标记为「保留」并切下一部' },
      { keys: ['2', '小键盘 2'], desc: '标记为「不保留」并切下一部' },
      { keys: ['3', '小键盘 3'], desc: '暂时跳过（保留未分类）' },
      { keys: ['Z', 'Ctrl+Z'], desc: '一键撤回上一次分类 / 跳过 / 同文件夹操作' },
    ],
  },
  {
    title: '浏览与预览',
    items: [
      { keys: ['←', '→'], desc: '切换上一部 / 下一部影片' },
      { keys: ['P', '空格'], desc: '打开原片在线预览弹窗' },
      { keys: ['F'], desc: '开关「同文件夹批量」瀑布流模式' },
      { keys: ['[', '-'], desc: '缩小展示墙截图（显示更多列）' },
      { keys: [']', '='], desc: '放大展示墙截图（单图更大）' },
    ],
  },
  {
    title: '灯箱与弹窗',
    items: [
      { keys: ['←', '→'], desc: '在放大灯箱中切换上一张 / 下一张截图' },
      { keys: ['Esc'], desc: '关闭放大灯箱、原片预览或本帮助窗口' },
      { keys: ['?'], desc: '打开 / 关闭快捷键说明' },
    ],
  },
];

export function ShortcutHelpModal({ open, onClose }: ShortcutHelpModalProps) {
  return (
    <Modal open={open} title="键盘快捷键一览" onClose={onClose}>
      <div className="shortcut-groups">
        {GROUPS.map((group) => (
          <section key={group.title} className="shortcut-group">
            <h4>{group.title}</h4>
            <ul className="shortcut-list">
              {group.items.map((item) => (
                <li key={item.desc} className="shortcut-item">
                  <span className="shortcut-keys">
                    {item.keys.map((keyLabel) => (
                      <kbd key={keyLabel} className="kbd-chip">
                        {keyLabel}
                      </kbd>
                    ))}
                  </span>
                  <span className="shortcut-desc">{item.desc}</span>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </Modal>
  );
}
