import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// 开发环境：所有 /api 请求代理到本机 FastAPI（127.0.0.1:8080）。
// 生产环境：前端构建为静态文件，由后端同源提供 /api 与 /。
export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: false,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2022',
  },
});
