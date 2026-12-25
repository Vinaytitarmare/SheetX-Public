import { useEffect, useRef, useState } from 'react';

const SplashScreen = ({ onFinish, durationMs = 3000 }) => {
  const [fading, setFading] = useState(false);
  const onFinishRef = useRef(onFinish);

  useEffect(() => {
    onFinishRef.current = onFinish;
  }, [onFinish]);

  useEffect(() => {
    const fadeStart = Math.max(0, durationMs - 450);
    const fadeTimer = setTimeout(() => setFading(true), fadeStart);
    const doneTimer = setTimeout(() => {
      if (onFinishRef.current) onFinishRef.current();
    }, durationMs);

    return () => {
      clearTimeout(fadeTimer);
      clearTimeout(doneTimer);
    };
  }, [durationMs]);

  return (
    <div className={`splash-screen ${fading ? 'splash-fade-out' : ''}`} aria-label="Loading SheetX">
      <div className="splash-glow" />
      <div className="splash-brand">
        <div className="splash-logo-wrap">
          <img src="/logo.png" alt="SheetX" className="splash-logo" />
        </div>
        <h1 className="splash-title">SheetX</h1>
      </div>
    </div>
  );
};

export default SplashScreen;
