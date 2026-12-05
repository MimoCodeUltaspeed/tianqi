/* ==========================================================================
   天启官网交互脚本
   ========================================================================== */
(function () {
  'use strict';

  /* ---------- 导航栏：滚动后加背景 ---------- */
  const navbar = document.getElementById('navbar');
  const onScroll = () => {
    navbar.classList.toggle('scrolled', window.scrollY > 30);
  };
  window.addEventListener('scroll', onScroll, { passive: true });
  onScroll();

  /* ---------- 移动端菜单 ---------- */
  const menuToggle = document.getElementById('menuToggle');
  const navLinks = document.getElementById('navLinks');

  menuToggle.addEventListener('click', () => {
    const open = navLinks.classList.toggle('open');
    menuToggle.classList.toggle('open', open);
    document.body.style.overflow = open ? 'hidden' : '';
  });

  // 点击菜单项后自动收起
  navLinks.querySelectorAll('a').forEach((link) => {
    link.addEventListener('click', () => {
      navLinks.classList.remove('open');
      menuToggle.classList.remove('open');
      document.body.style.overflow = '';
    });
  });

  /* ---------- 入场动画（滚动到可见时显示） ---------- */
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

  /* ---------- 数字滚动动画 ---------- */
  const animateCount = (el) => {
    const target = parseFloat(el.dataset.count);
    const duration = 1400;
    const start = performance.now();

    const tick = (now) => {
      const progress = Math.min((now - start) / duration, 1);
      // easeOutCubic 缓动
      const eased = 1 - Math.pow(1 - progress, 3);
      el.textContent = target % 1 === 0
        ? Math.round(target * eased).toString()
        : (target * eased).toFixed(1);
      if (progress < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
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

  /* ---------- 应用场景 Tabs ---------- */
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
        // 重新触发面板内卡片的入场动画
        panel.querySelectorAll('.reveal').forEach((el) => el.classList.add('visible'));
      }
    });
  });

  /* ---------- FAQ 手风琴 ---------- */
  const faqItems = document.querySelectorAll('.faq-item');

  faqItems.forEach((item) => {
    const btn = item.querySelector('.faq-q');
    const answer = item.querySelector('.faq-a');

    btn.addEventListener('click', () => {
      const isOpen = item.classList.contains('open');

      // 收起其他项（单开模式）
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

  /* ---------- 订阅：月付 / 年付切换 ---------- */
  const billingToggle = document.getElementById('billingToggle');
  const labelMonthly = document.getElementById('labelMonthly');
  const labelYearly = document.getElementById('labelYearly');
  const priceNums = document.querySelectorAll('.price-num');

  billingToggle.addEventListener('click', () => {
    const yearly = billingToggle.classList.toggle('on');

    labelMonthly.classList.toggle('active', !yearly);
    labelYearly.classList.toggle('active', yearly);

    priceNums.forEach((num) => {
      const value = yearly ? num.dataset.yearly : num.dataset.monthly;
      // 数字变化时加个小动画
      num.style.transition = 'opacity 0.18s ease';
      num.style.opacity = '0.2';
      setTimeout(() => {
        num.textContent = value;
        num.style.opacity = '1';
      }, 180);
    });
  });
})();
