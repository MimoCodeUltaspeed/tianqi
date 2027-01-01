/* ==========================================================================
   天启官网交互脚本 · 深空浩瀚版
   ========================================================================== */
(function () {
  'use strict';

  /* ================= 星空引擎 ================= */
  const canvas = document.getElementById('starfield');
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  if (canvas && canvas.getContext) {
    const ctx = canvas.getContext('2d');
    let stars = [];
    let meteors = [];
    let W = 0, H = 0, dpr = 1;
    let nextMeteor = performance.now() + 2500;

    function resize() {
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      W = Math.floor(window.innerWidth * dpr);
      H = Math.floor(window.innerHeight * dpr);
      canvas.width = W;
      canvas.height = H;
      makeStars();
      if (reducedMotion) drawStatic();
    }

    function makeStars() {
      const count = Math.min(240, Math.floor((window.innerWidth * window.innerHeight) / 6800));
      stars = Array.from({ length: count }, () => ({
        x: Math.random() * W,
        y: Math.random() * H,
        r: (Math.random() * 1.3 + 0.3) * dpr,
        phase: Math.random() * Math.PI * 2,
        speed: 0.4 + Math.random() * 1.3,
        depth: Math.random() * 0.9 + 0.1, // 视差层级
      }));
    }

    function drawStatic() {
      ctx.clearRect(0, 0, W, H);
      for (const s of stars) {
        ctx.globalAlpha = 0.75;
        ctx.fillStyle = '#fff';
        ctx.beginPath();
        ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;
    }

    function tick(now) {
      ctx.clearRect(0, 0, W, H);
      const sy = (window.scrollY || 0) * dpr;

      // 闪烁的星星（带滚动视差）
      for (const s of stars) {
        const tw = 0.3 + 0.7 * Math.abs(Math.sin((now / 1000) * s.speed + s.phase));
        let y = (s.y - sy * s.depth * 0.1) % H;
        if (y < 0) y += H;
        ctx.globalAlpha = tw * 0.9;
        ctx.fillStyle = '#ffffff';
        ctx.beginPath();
        ctx.arc(s.x, y, s.r, 0, Math.PI * 2);
        ctx.fill();
      }

      // 偶尔一颗流星
      if (now > nextMeteor) {
        nextMeteor = now + 3500 + Math.random() * 6000;
        meteors.push({
          x: Math.random() * W * 0.7 + W * 0.2,
          y: Math.random() * H * 0.3,
          vx: -(4 + Math.random() * 3) * dpr,
          vy: (2 + Math.random() * 1.5) * dpr,
          life: 1,
        });
      }
      for (let i = meteors.length - 1; i >= 0; i--) {
        const m = meteors[i];
        m.x += m.vx;
        m.y += m.vy;
        m.life -= 0.02;
        if (m.life <= 0) { meteors.splice(i, 1); continue; }
        const tail = 18 * dpr;
        const grad = ctx.createLinearGradient(m.x, m.y, m.x + tail, m.y - tail * 0.6);
        grad.addColorStop(0, 'rgba(255,255,255,' + (0.85 * m.life) + ')');
        grad.addColorStop(1, 'rgba(255,255,255,0)');
        ctx.globalAlpha = 1;
        ctx.strokeStyle = grad;
        ctx.lineWidth = 1.2 * dpr;
        ctx.beginPath();
        ctx.moveTo(m.x, m.y);
        ctx.lineTo(m.x + tail, m.y - tail * 0.6);
        ctx.stroke();
      }

      ctx.globalAlpha = 1;
      requestAnimationFrame(tick);
    }

    window.addEventListener('resize', resize, { passive: true });
    resize();
    if (!reducedMotion) requestAnimationFrame(tick);
  }

  /* ================= 导航栏：滚动后加背景 ================= */
  const navbar = document.getElementById('navbar');
  const onScroll = () => {
    navbar.classList.toggle('scrolled', window.scrollY > 30);
  };
  window.addEventListener('scroll', onScroll, { passive: true });
  onScroll();

  /* ================= 移动端菜单 ================= */
  const menuToggle = document.getElementById('menuToggle');
  const navLinks = document.getElementById('navLinks');

  if (menuToggle && navLinks) {
    menuToggle.addEventListener('click', () => {
      const open = navLinks.classList.toggle('open');
      menuToggle.classList.toggle('open', open);
      document.body.style.overflow = open ? 'hidden' : '';
    });

    navLinks.querySelectorAll('a').forEach((link) => {
      link.addEventListener('click', () => {
        navLinks.classList.remove('open');
        menuToggle.classList.remove('open');
        document.body.style.overflow = '';
      });
    });
  }

  /* ================= 官方订阅门户对接（站点已合并，TQ_API_BASE 留空 = 同域路径） ================= */
  const TQ_API_BASE = (window.TQ_API_BASE || '').trim().replace(/\/+$/, '');
  document.querySelectorAll('[data-tq-subscribe], [data-tq-register]').forEach((a) => {
    a.href = TQ_API_BASE + '/subscribe';
    a.target = '_blank';
    a.rel = 'noopener';
  });
  document.querySelectorAll('[data-tq-docs]').forEach((a) => {
    a.href = TQ_API_BASE + '/docs';
    a.target = '_blank';
    a.rel = 'noopener';
  });

  /* ================= 入场动画 ================= */
  const revealObserver = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add('visible');
          revealObserver.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.12, rootMargin: '0px 0px -40px 0px' }
  );

  document.querySelectorAll('.reveal').forEach((el) => revealObserver.observe(el));

  /* ================= 数字滚动动画 ================= */
  const animateCount = (el) => {
    const target = parseFloat(el.dataset.count);
    const duration = 1400;
    const start = performance.now();

    const tickCount = (now) => {
      const progress = Math.min((now - start) / duration, 1);
      const eased = 1 - Math.pow(1 - progress, 3);
      el.textContent = target % 1 === 0
        ? Math.round(target * eased).toString()
        : (target * eased).toFixed(1);
      if (progress < 1) requestAnimationFrame(tickCount);
    };
    requestAnimationFrame(tickCount);
  };

  const statObserver = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          animateCount(entry.target);
          statObserver.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.6 }
  );

  document.querySelectorAll('.stat-num').forEach((el) => statObserver.observe(el));

  /* ================= 应用场景 Tabs ================= */
  const tabs = document.querySelectorAll('.scene-tab');
  const panels = document.querySelectorAll('.scene-panel');

  tabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      tabs.forEach((t) => t.classList.remove('active'));
      panels.forEach((p) => p.classList.remove('active'));

      tab.classList.add('active');
      const panel = document.getElementById(`scene-${tab.dataset.scene}`);
      if (panel) {
        panel.classList.add('active');
        panel.querySelectorAll('.reveal').forEach((el) => el.classList.add('visible'));
      }
    });
  });

  /* ================= FAQ 手风琴 ================= */
  const faqItems = document.querySelectorAll('.faq-item');

  faqItems.forEach((item) => {
    const btn = item.querySelector('.faq-q');
    const answer = item.querySelector('.faq-a');

    btn.addEventListener('click', () => {
      const isOpen = item.classList.contains('open');

      faqItems.forEach((other) => {
        other.classList.remove('open');
        other.querySelector('.faq-a').style.maxHeight = null;
      });

      if (!isOpen) {
        item.classList.add('open');
        answer.style.maxHeight = answer.scrollHeight + 'px';
      }
    });
  });

  /* ================= 订阅：月付 / 年付切换 ================= */
  const billingToggle = document.getElementById('billingToggle');
  const labelMonthly = document.getElementById('labelMonthly');
  const labelYearly = document.getElementById('labelYearly');
  const priceNums = document.querySelectorAll('.price-num');

  if (billingToggle && labelMonthly && labelYearly) {
    billingToggle.addEventListener('click', () => {
      const yearly = billingToggle.classList.toggle('on');

      labelMonthly.classList.toggle('active', !yearly);
      labelYearly.classList.toggle('active', yearly);

      priceNums.forEach((num) => {
        const value = yearly ? num.dataset.yearly : num.dataset.monthly;
        num.style.transition = 'opacity 0.18s ease';
        num.style.opacity = '0.2';
        setTimeout(() => {
          num.textContent = value;
          num.style.opacity = '1';
        }, 180);
      });
    });
  }

  /* ================= GitHub Star 数（实时读取，失败则隐藏数字） ================= */
  const starEls = document.querySelectorAll('[data-tq-stars]');
  if (starEls.length) {
    fetch('https://api.github.com/repos/MimoCodeUltaspeed/tianqi', {
      headers: { Accept: 'application/vnd.github+json' }
    })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error('github api ' + r.status))))
      .then((data) => {
        if (typeof data.stargazers_count !== 'number') return;
        const n = data.stargazers_count;
        const text = n >= 1000 ? (n / 1000).toFixed(1).replace(/\.0$/, '') + 'k' : String(n);
        starEls.forEach((el) => {
          el.textContent = text;
          el.hidden = false;
        });
      })
      .catch(() => {});
  }
})();
