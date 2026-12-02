import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { useAuth } from '../context/AuthContext';
import { useFilterQueue } from '../context/FilterQueueContext';
import { useStats } from '../context/StatsContext';
import type { AppRoute } from '../hooks/useHashRoute';
import { hasExplorerOpener, openFolderInExplorer } from '../lib/desktop';
import { formatBytes, formatCount } from '../lib/format';
import { ShortcutHelpModal } from './common/ShortcutHelpModal';
import { Spinner } from './common/Spinner';
import { IconCopy, IconKeyboard, IconLogout, IconRefresh, IconSettings, IconTrash } from './Icons';

/** 单行显示完整文件名和所在文件夹；优先缩小字号适配，极端长名可横向滚动。 */
function FittedFilename({ text, folder }: { text: string; folder: string }) {
  const boxRef = useRef<HTMLDivElement>(null);
  const textRef = useRef<HTMLHeadingElement>(null);
  const [fontSize, setFontSize] = useState(15);
  const [copied, setCopied] = useState(false);

  const copyFolder = async () => {
    if (!folder) return;
    try {
      await navigator.clipboard.writeText(folder);
    } catch {
      const textarea = document.createElement('textarea');
      textarea.value = folder;
      textarea.style.position = 'fixed';
      textarea.style.opacity = '0';
      document.body.appendChild(textarea);
      textarea.select();
      try {
        document.execCommand('copy');
      } finally {
        document.body.removeChild(textarea);
      }
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  };

  useLayoutEffect(() => {
    const box = boxRef.current;
    const el = textRef.current;
    if (!box || !el) return;
    const fit = () => {
      const available = Math.max(120, box.clientWidth - 16);
      let size = 15;
      el.style.fontSize = `${size}px`;
      while (size > 9.5 && el.scrollWidth > available) {
        size -= 0.5;
        el.style.fontSize = `${size}px`;
      }
      setFontSize(size);
    };
    fit();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(fit);
    observer.observe(box);
    return () => observer.disconnect();
  }, [text]);

  return (
    <div className="header-center" ref={boxRef}>
      <h1
        ref={textRef}
        className="header-filename header-filename--fit"
        title={text}
        style={{ fontSize: `${fontSize}px` }}
      >
        {text}
      </h1>
      {folder ? (
        <div className="header-folder">
          <span className="header-folder__path" title={folder}>
            {folder}
          </span>
          <button
            type="button"
            className="header-folder__copy"
            onClick={() => void copyFolder()}
            title="复制所在文件夹路径"
          >
            <IconCopy size={11} />
            <span>{copied ? '已复制' : '复制路径'}</span>
          </button>
          {hasExplorerOpener() ? (
            <button
              type="button"
              className="header-folder__copy"
              onClick={() => void openFolderInExplorer(folder)}
              title="在系统资源管理器中打开所在文件夹"
            >
              <span>打开目录</span>
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

interface AppHeaderProps {
  route: AppRoute;
  onNavigate: (route: AppRoute) => void;
}

export function AppHeader({ route, onNavigate }: AppHeaderProps) {
  const { version, authRequired, logout } = useAuth();
  const { stats } = useStats();
  const { current, session, counts: filterCounts, actions } = useFilterQueue();
  const [helpOpen, setHelpOpen] = useState(false);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      if (target) {
        const tag = target.tagName.toLowerCase();
        if (tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable) {
          return;
        }
      }
      if (event.key === '?' || (event.key === '/' && event.shiftKey)) {
        event.preventDefault();
        setHelpOpen((prev) => !prev);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, []);

  const counts = (route.name === 'filter' ? filterCounts : stats?.counts) ?? stats?.counts ?? filterCounts;

  const unclassifiedCount = counts?.unclassified ?? null;
  const keepCount = counts?.keep ?? null;
  const trashCount = counts?.trash ?? null;
  const trashBytes = stats?.trash_bytes;

  const navItems: {
    key: string;
    label: string;
    active: boolean;
    count: number | null;
    route: AppRoute;
    icon?: typeof IconSettings;
  }[] = [
    {
      key: 'unclassified',
      label: '未分类',
      active: route.name === 'filter' && route.category === 'unclassified',
      count: unclassifiedCount,
      route: { name: 'filter', category: 'unclassified' },
    },
    {
      key: 'keep',
      label: '保留',
      active: route.name === 'filter' && route.category === 'keep',
      count: keepCount,
      route: { name: 'filter', category: 'keep' },
    },
    {
      key: 'trash',
      label: '不保留',
      active: route.name === 'trash',
      count: trashCount,
      route: { name: 'trash' },
      icon: IconTrash,
    },
    {
      key: 'settings',
      label: '设置',
      active: route.name === 'settings',
      count: null,
      route: { name: 'settings' },
      icon: IconSettings,
    },
  ];

  const center =
    route.name === 'filter' ? (
      current ? (
        <FittedFilename
          text={current.filename}
          folder={current.path.replace(/[\\/][^\\/]+$/, '')}
        />
      ) : (
        <div className="header-center">
          <span className="header-placeholder">
            {session.loading ? (
              <>
                <Spinner size={14} /> 正在加载影片…
              </>
            ) : (
              '筛选队列'
            )}
          </span>
        </div>
      )
    ) : route.name === 'trash' ? (
      <div className="header-center">
        <h1 className="header-filename header-filename--page">不保留影片</h1>
        {trashCount !== null ? (
          <span className="header-subcount">
            {formatCount(trashCount)} 部
            {typeof trashBytes === 'number' && trashBytes > 0
              ? ` · 约 ${formatBytes(trashBytes)}`
              : ''}
          </span>
        ) : null}
      </div>
    ) : (
      <div className="header-center">
        <h1 className="header-filename header-filename--page">系统设置</h1>
      </div>
    );

  return (
    <>
      <header className="app-header">
        <div className="header-left">
          <div className="header-brand">
            <span className="brand-mark" aria-hidden="true">
              DK
            </span>
            <span className="brand-name">影片快筛</span>
          </div>

          <nav className="header-nav" aria-label="主导航">
            {navItems.map((item) => {
              const Icon = item.icon;
              return (
                <button
                  key={item.key}
                  type="button"
                  className={`nav-tab${item.active ? ' is-active' : ''}`}
                  onClick={() => onNavigate(item.route)}
                  aria-current={item.active ? 'page' : undefined}
                >
                  {Icon && item.key === 'settings' ? <Icon size={14} /> : null}
                  <span>{item.label}</span>
                  {item.count !== null ? (
                    <span className={`nav-count${item.count > 0 ? '' : ' nav-count--zero'}`}>
                      {item.count > 9999 ? '9999+' : formatCount(item.count)}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </nav>
        </div>

        {center}

        <div className="header-actions">
          <button
            type="button"
            className="icon-btn"
            onClick={() => setHelpOpen(true)}
            aria-label="快捷键说明"
            title="快捷键说明（按 ?）"
          >
            <IconKeyboard size={16} />
          </button>
          {route.name === 'filter' ? (
            <button
              type="button"
              className="icon-btn"
              onClick={actions.refresh}
              aria-label="重新加载筛选队列"
              title="重新加载筛选队列"
              disabled={session.loading}
            >
              {session.loading ? <Spinner size={16} /> : <IconRefresh size={16} />}
            </button>
          ) : null}
          {version ? <span className="header-version">v{version}</span> : null}
          {authRequired ? (
            <button
              type="button"
              className="icon-btn"
              onClick={() => void logout()}
              aria-label="退出登录"
              title="退出登录"
            >
              <IconLogout size={16} />
            </button>
          ) : null}
        </div>
      </header>

      <ShortcutHelpModal open={helpOpen} onClose={() => setHelpOpen(false)} />
    </>
  );
}
