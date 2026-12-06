/**
 * ORDIUM Data Stream Environment
 * Subtle 3D background data paths, flowing signal lines, and floating nodes.
 */

import React, { useEffect, useRef } from 'react';

export const DataStreamCanvas: React.FC<{ className?: string }> = ({ className = '' }) => {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let width = (canvas.width = window.innerWidth);
    let height = (canvas.height = window.innerHeight);

    const handleResize = () => {
      if (!canvas) return;
      width = canvas.width = window.innerWidth;
      height = canvas.height = window.innerHeight;
    };
    window.addEventListener('resize', handleResize);

    // Particle nodes
    const particleCount = Math.min(45, Math.floor(width / 35));
    const particles = Array.from({ length: particleCount }, () => ({
      x: Math.random() * width,
      y: Math.random() * height,
      vx: (Math.random() - 0.5) * 0.35,
      vy: (Math.random() - 0.5) * 0.35,
      radius: Math.random() * 1.5 + 0.8,
      color: Math.random() > 0.75 ? '#22D3EE' : (Math.random() > 0.85 ? '#22d3ee' : '#94A3B8')
    }));

    let animId = 0;
    let running = false;

    const render = () => {
      ctx.clearRect(0, 0, width, height);

      if (!prefersReducedMotion) {
        // Move particles
        particles.forEach(p => {
          p.x += p.vx;
          p.y += p.vy;
          if (p.x < 0) p.x = width;
          if (p.x > width) p.x = 0;
          if (p.y < 0) p.y = height;
          if (p.y > height) p.y = 0;

          // Draw node
          ctx.beginPath();
          ctx.arc(p.x, p.y, p.radius, 0, Math.PI * 2);
          ctx.fillStyle = p.color;
          ctx.globalAlpha = 0.35;
          ctx.fill();
        });

        // Draw connecting links when close
        ctx.lineWidth = 0.5;
        for (let i = 0; i < particles.length; i++) {
          for (let j = i + 1; j < particles.length; j++) {
            const dx = particles[i].x - particles[j].x;
            const dy = particles[i].y - particles[j].y;
            const dist = Math.sqrt(dx * dx + dy * dy);

            if (dist < 130) {
              ctx.beginPath();
              ctx.moveTo(particles[i].x, particles[i].y);
              ctx.lineTo(particles[j].x, particles[j].y);
              ctx.strokeStyle = '#22d3ee';
              ctx.globalAlpha = (1 - dist / 130) * 0.12;
              ctx.stroke();
            }
          }
        }
      }

      if (running) animId = requestAnimationFrame(render);
    };

    // Paint one still frame now; move only after the visitor interacts. A background
    // that changes every frame keeps the page from ever looking "finished" and slows
    // first rendering on phones (Speed Index), for no benefit before anyone looks at it.
    render();
    const events: (keyof WindowEventMap)[] = ['pointermove', 'pointerdown', 'scroll', 'touchstart', 'keydown'];
    const start = () => {
      events.forEach(name => window.removeEventListener(name, start));
      if (prefersReducedMotion || running || document.hidden) return;
      running = true;
      animId = requestAnimationFrame(render);
    };
    const handleVisibility = () => {
      if (document.hidden) { running = false; cancelAnimationFrame(animId); }
    };
    if (!prefersReducedMotion) events.forEach(name => window.addEventListener(name, start, { passive: true }));
    document.addEventListener('visibilitychange', handleVisibility);

    return () => {
      running = false;
      cancelAnimationFrame(animId);
      events.forEach(name => window.removeEventListener(name, start));
      document.removeEventListener('visibilitychange', handleVisibility);
      window.removeEventListener('resize', handleResize);
    };
  }, []);

  return (
    <canvas
      ref={canvasRef}
      className={`pointer-events-none fixed inset-0 z-0 opacity-60 ${className}`}
      aria-hidden="true"
    />
  );
};
