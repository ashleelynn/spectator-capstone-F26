import { defineConfig, loadEnv } from 'vite';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { agentMiddleware } from './server/agent.js';

const root = path.dirname(fileURLToPath(import.meta.url));

// Serves POST /api/agent from the dev and preview servers. OPENROUTER_* / OPENAI_* values are read on the
// server from web/.env.local; only VITE_* values are ever sent to the browser, so the key stays private.
function agentShaft() {
  const mount = (server) => {
    const mode = server.config.mode;
    const getEnv = () => loadEnv(mode, root, ['OPENROUTER_', 'OPENAI_']);
    server.middlewares.use(agentMiddleware({ root, getEnv }));
  };
  return { name: 'agent-shaft', configureServer: mount, configurePreviewServer: mount };
}

export default defineConfig({
  plugins: [agentShaft()],
  build: {
    rollupOptions: {
      // the room explorer, the hall page that links into it, and the sunlight method page
      input: {
        main: path.join(root, 'index.html'),
        hall: path.join(root, 'hall.html'),
        sunlight: path.join(root, 'sunlight.html'),
      },
    },
  },
});
