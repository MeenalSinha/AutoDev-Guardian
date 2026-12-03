import { defineConfig, transformWithEsbuild } from 'vite'
import react from '@vitejs/plugin-react'

const jsxInJsPlugin = {
  name: 'jsx-in-js',
  enforce: 'pre',
  transform(code, id) {
    if (/src[\\/].*\.js$/.test(id) && !id.includes('node_modules')) {
      return transformWithEsbuild(code, id, { loader: 'jsx', jsx: 'automatic' })
    }
  },
}

export default defineConfig({
  plugins: [jsxInJsPlugin, react()],
  esbuild: {
    loader: 'jsx',
    include: /src[\\/].*\.[jt]sx?$/,
    exclude: [],
  },
  optimizeDeps: {
    esbuildOptions: {
      loader: {
        '.js': 'jsx',
      },
    },
  },
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'build',
    rollupOptions: {
      input: {
        main: './index.html',
      },
      output: {
        manualChunks: {
          'react-vendor': ['react', 'react-dom', 'react-router-dom'],
        },
      },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    clearMocks: true,
  },
})
