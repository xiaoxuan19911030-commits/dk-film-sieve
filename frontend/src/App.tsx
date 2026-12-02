import { AuthProvider, useAuth } from './context/AuthContext';
import { FilterQueueProvider } from './context/FilterQueueContext';
import { SettingsProvider } from './context/SettingsContext';
import { StatsProvider } from './context/StatsContext';
import { ToastProvider } from './context/ToastContext';
import { ErrorBoundary } from './components/common/ErrorBoundary';
import { Spinner } from './components/common/Spinner';
import { LoginPage } from './components/LoginPage';
import { Shell } from './components/Shell';

function BootScreen() {
  return (
    <div className="boot-screen">
      <div className="boot-mark">DK</div>
      <p>正在连接服务…</p>
      <Spinner size={20} />
    </div>
  );
}

function AppContent() {
  const { status } = useAuth();

  if (status === 'checking') return <BootScreen />;
  if (status === 'anonymous') return <LoginPage />;

  return (
    <SettingsProvider>
      <StatsProvider>
        <FilterQueueProvider>
          <Shell />
        </FilterQueueProvider>
      </StatsProvider>
    </SettingsProvider>
  );
}

export default function App() {
  return (
    <ErrorBoundary>
      <ToastProvider>
        <AuthProvider>
          <AppContent />
        </AuthProvider>
      </ToastProvider>
    </ErrorBoundary>
  );
}
