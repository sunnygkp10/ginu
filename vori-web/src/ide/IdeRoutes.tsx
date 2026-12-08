import { Route, Routes } from 'react-router-dom';
import { ErrorBoundary } from '../components/ErrorBoundary';
import { TooltipProvider } from '../components/Tooltip';
import { useLive } from '../store/live';
import IdeScreen from './IdeScreen';

/** `/ide/:id` on its own: no rail, no voice bar, no loading screen — the
 *  panel is narrow, and the screen explains its own connecting state. */
export default function IdeRoutes() {
  const resyncs = useLive((s) => s.resyncs);
  return (
    <TooltipProvider>
      <div className="h-full bg-bg text-fg">
        <Routes>
          <Route path="/ide/:id" element={
            <ErrorBoundary resetKey={resyncs} surface="ide"><IdeScreen /></ErrorBoundary>} />
        </Routes>
      </div>
    </TooltipProvider>
  );
}
