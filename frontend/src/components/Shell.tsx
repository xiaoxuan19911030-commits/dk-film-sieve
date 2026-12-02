import { AppHeader } from './AppHeader';
import { FilterPage } from './filter/FilterPage';
import { SettingsPage } from './settings/SettingsPage';
import { TrashPage } from './trash/TrashPage';
import { useHashRoute } from '../hooks/useHashRoute';

export function Shell() {
  const { route, navigate } = useHashRoute();

  return (
    <div className="app-shell">
      <AppHeader route={route} onNavigate={navigate} />
      <main className="app-main">
        {route.name === 'filter' ? (
          <FilterPage key={route.category} category={route.category} onNavigate={navigate} />
        ) : null}
        {route.name === 'trash' ? <TrashPage onNavigate={navigate} /> : null}
        {route.name === 'settings' ? <SettingsPage /> : null}
      </main>
    </div>
  );
}
