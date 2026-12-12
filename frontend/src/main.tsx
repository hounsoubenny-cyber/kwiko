import {StrictMode} from 'react';
import {createRoot} from 'react-dom/client';
import App from './App.tsx';
import {ConfigProvider} from './context/ConfigContext.tsx';
import './index.css';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {/* Charge /config.json (URL de l'API) AVANT d'afficher l'app : sans ça, les appels partent vers localhost:8000 */}
    <ConfigProvider>
      <App />
    </ConfigProvider>
  </StrictMode>,
);
