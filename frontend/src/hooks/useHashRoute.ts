import { useCallback, useEffect, useState } from 'react';
import type { FilterCategory } from '../types/api';

export type AppRoute =
  | { name: 'filter'; category: FilterCategory }
  | { name: 'trash' }
  | { name: 'settings' };

const DEFAULT_ROUTE: AppRoute = { name: 'filter', category: 'unclassified' };

export function parseHash(hash: string): AppRoute {
  const raw = hash.replace(/^#\/?/, '').replace(/\/+$/, '');
  const [segment, sub] = raw.split('/');
  if (segment === 'trash') return { name: 'trash' };
  if (segment === 'settings') return { name: 'settings' };
  if (segment === 'filter' && (sub === 'keep' || sub === 'unclassified')) {
    return { name: 'filter', category: sub };
  }
  return DEFAULT_ROUTE;
}

export function routeToHash(route: AppRoute): string {
  if (route.name === 'trash') return '#/trash';
  if (route.name === 'settings') return '#/settings';
  return `#/filter/${route.category}`;
}

export function useHashRoute(): { route: AppRoute; navigate: (next: AppRoute) => void } {
  const [route, setRoute] = useState<AppRoute>(() =>
    typeof window === 'undefined' ? DEFAULT_ROUTE : parseHash(window.location.hash),
  );

  useEffect(() => {
    if (!window.location.hash) {
      window.history.replaceState(null, '', routeToHash(parseHash('')));
    }
    const handleHashChange = () => setRoute(parseHash(window.location.hash));
    window.addEventListener('hashchange', handleHashChange);
    return () => window.removeEventListener('hashchange', handleHashChange);
  }, []);

  const navigate = useCallback((next: AppRoute) => {
    const hash = routeToHash(next);
    if (window.location.hash === hash) {
      setRoute(next);
      return;
    }
    window.location.hash = hash;
  }, []);

  return { route, navigate };
}
