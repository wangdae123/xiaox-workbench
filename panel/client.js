window.__ModuleLoader__.load({
  id: '@local/firecheck-workbench',
  factory(require) {
    const React = require('react');
    const { createElement: h, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } = React;
    const panelId = 'firecheck';
    const workspaceCacheKey = 'firecheck-workspace-path';
    function detectScriptUrl() {
      try {
        if (typeof document !== 'undefined') {
          if (document.currentScript?.src) return document.currentScript.src;
          const scripts = Array.from(document.scripts ?? []).map(script => script.src).filter(Boolean);
          const match = scripts.find(src => /firecheck-workbench|\/(?:firecheck|xiaox-workbench)\/panel\/client\.js/u.test(src));
          if (match) return match;
        }
      } catch {}
      return '';
    }
    const pluginScriptUrl = detectScriptUrl();
    function detectInitialWorkspace() {
      try {
        if (pluginScriptUrl.startsWith('file://') && pluginScriptUrl.endsWith('/panel/client.js')) {
          const url = new URL('../', pluginScriptUrl);
          const path = decodeURIComponent(url.pathname).replace(/\/$/u, '');
          return url.host ? `//${url.host}${path}` : path.replace(/^\/(?=[A-Za-z]:\/)/u, '');
        }
      } catch {}
      return localStorage.getItem(workspaceCacheKey) || '';
    }
    let workspace = detectInitialWorkspace();
    const sessionStorageKey = target => `firecheck-session:${target}`;
    const palettes = {
      cobalt: { label: '钴蓝白', colors: {
          '--fc-bg': '#F5F7FC', '--fc-rail': '#1E3158', '--fc-card': '#FFFFFF',
          '--fc-border': '#D6DFF0', '--fc-control-border': '#7181A3', '--fc-fg': '#17263F',
          '--fc-muted': '#4A5F80', '--fc-action': '#234ABF', '--fc-action-hover': '#1B3796',
          '--fc-on-action': '#FFFFFF', '--fc-accent': '#24449D', '--fc-accent-bg': '#DFE8FF',
          '--fc-equipment': '#3D5070', '--fc-equipment-bg': '#E8EDF6', '--fc-hero': '#EEF3FF',
          '--fc-hero-end': '#D6E3FF', '--fc-hero-fg': '#172C64', '--fc-hero-muted': '#354B84',
          '--fc-ink': '#315FC3', '--fc-rail-fg': '#EFF4FF', '--fc-rail-muted': '#C1CFEA',
          '--fc-rail-hover': '#2B406B', '--fc-rail-active': '#3C5690', '--fc-rail-accent': '#FFFFFF',
          '--fc-rail-line': '#314977', '--fc-brand-bg': '#DDE8FF', '--fc-brand-fg': '#18367F',
      } },
      graphite: { label: '石墨橙', colors: {
          '--fc-bg': '#F2F1EE', '--fc-rail': '#E8E6E2', '--fc-card': '#FFFFFF',
          '--fc-border': '#D6D3CC', '--fc-control-border': '#7F7971', '--fc-fg': '#262422',
          '--fc-muted': '#57524A', '--fc-action': '#F3824E', '--fc-action-hover': '#F59970',
          '--fc-on-action': '#301B14', '--fc-accent': '#953D1A', '--fc-accent-bg': '#FBE3D5',
          '--fc-equipment': '#504D47', '--fc-equipment-bg': '#EEECE8', '--fc-hero': '#27282C',
          '--fc-hero-end': '#3C3E43', '--fc-hero-fg': '#FFF7F1', '--fc-hero-muted': '#E7DAD2',
          '--fc-ink': '#FFAD7E',
      } },
      seaglass: { label: '海盐青', colors: {
          '--fc-bg': '#EFF7F4', '--fc-rail': '#DCEDE7', '--fc-card': '#FDFFFE',
          '--fc-border': '#C8DED6', '--fc-control-border': '#66877B', '--fc-fg': '#19342E',
          '--fc-muted': '#3B6259', '--fc-action': '#006658', '--fc-action-hover': '#005247',
          '--fc-on-action': '#FFFFFF', '--fc-accent': '#005F50', '--fc-accent-bg': '#CDEBE1',
          '--fc-equipment': '#284F66', '--fc-equipment-bg': '#E0EEF6', '--fc-hero': '#F9FFFD',
          '--fc-hero-end': '#D7F1E6', '--fc-hero-fg': '#114D41', '--fc-hero-muted': '#305F55',
          '--fc-ink': '#318B72',
      } },
      mulberry: { label: '梅子红', colors: {
          '--fc-bg': '#FCF4F6', '--fc-rail': '#F6E7EC', '--fc-card': '#FFFCFD',
          '--fc-border': '#E8D2DC', '--fc-control-border': '#9B7183', '--fc-fg': '#3F2331',
          '--fc-muted': '#6C4959', '--fc-action': '#90164F', '--fc-action-hover': '#76113E',
          '--fc-on-action': '#FFFFFF', '--fc-accent': '#881745', '--fc-accent-bg': '#F2D6E2',
          '--fc-equipment': '#54436F', '--fc-equipment-bg': '#ECE5F6', '--fc-hero': '#60253E',
          '--fc-hero-end': '#824964', '--fc-hero-fg': '#FFF4F8', '--fc-hero-muted': '#F9D9E7',
          '--fc-ink': '#F5B9D0',
      } },
      midnight: { label: '午夜金', colors: {
          colorScheme: 'dark', '--fc-bg': '#141B2B', '--fc-rail': '#1A2438',
          '--fc-card': '#202B43', '--fc-border': '#354362', '--fc-control-border': '#8291AA',
          '--fc-fg': '#F0F3FB', '--fc-muted': '#BAC6DF', '--fc-action': '#F3CE78',
          '--fc-action-hover': '#FADB94', '--fc-on-action': '#332707', '--fc-accent': '#F5D58B',
          '--fc-accent-bg': '#493D27', '--fc-equipment': '#C6D9FF', '--fc-equipment-bg': '#2D4369',
          '--fc-hero': '#1E2D4E', '--fc-hero-end': '#314A75', '--fc-hero-fg': '#FFF5DD',
          '--fc-hero-muted': '#D9E3F9', '--fc-ink': '#E7BD63', '--fc-success': '#A6E6C1',
          '--fc-success-bg': '#233F38', '--fc-gold': '#FFCE96', '--fc-gold-bg': '#523A2A',
          '--fc-danger': '#FFC8CD', '--fc-danger-bg': '#512D3B',
      } },
    };
    const themeKey = 'firecheck-theme';
    const operations = {
      drawings: {
        label: '消防图纸整理', nav: '图纸整理', action: '开始整理',
        description: '识别图签，按单体和专业归档。', output: 'ZIP 和整理清单',
        formats: 'ZIP、RAR、7Z、PDF', accept: '.zip,.rar,.7z,.pdf',
      },
      equipment: {
        label: '设备清单', nav: '设备清单', action: '读取清单',
        description: '核对提取结果，再按原模板生成清单。', output: 'Excel 清单（.xls）',
        formats: 'XLS、XLSX、CSV、DOC、DOCX', accept: '.xls,.xlsx,.csv,.doc,.docx',
      },
      lookup: {
        label: '设备与部位查找', nav: '图纸查找', action: '开始查找',
        description: '在平面图上框出设备和房间，打包下载 PDF 副本。', output: '标框 PDF 图纸压缩包（.zip）',
      },
    };
    const navigation = { home: '首页', drawings: '图纸整理', equipment: '设备清单', lookup: '图纸查找', history: '批次记录', files: '文件管理', wechat: '微信助手' };
    const statuses = {
      copying: '正在导入', running: '正在处理', exporting: '正在导出', preview: '等待确认',
      paused: '已暂停', completed: '已完成', partial: '部分完成', review: '待复核', failed: '处理失败',
    };
    const active = new Set(['copying', 'running', 'exporting']);
    const equipmentFields = ['系统', '设备名称', '数量', '出厂日期', '型号 / 厂家', '证明文件', '合格证'];
    const lookupTargets = ['气体灭火系统', '防火窗', '消防水泵房', '报警阀间', '排烟风机房', '送风机房', '加压送风机房', '补风机房', '消防电梯机房', '发电机房'];
    const drawingFields = ['判断单体', '判断专业', '整理图名', '整理图号', '命名依据', '原PDF页码', '状态', '说明'];
    const emptyDraft = { files: [], project: null };
    function suggestProject(files, kind) {
      const stems = files.map(file => file.name.replace(/\.[^.]+$/u, ''));
      if (kind === 'drawings') {
        const project = stems[0]?.match(/^(.+?)_(?:建筑|电气|给排水|暖通|装修|幕墙|结构)_.+$/u)?.[1];
        if (project && stems.every(stem => stem.startsWith(`${project}_`))) return project.trim().slice(0, 100);
      }
      return (stems[0] || '').replace(/[_ -]*(?:收图纸|图纸|设备清单)$/u, '').slice(0, 100);
    }
    const dateTime = new Intl.DateTimeFormat('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false });
    const clockDate = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'long' });
    const clockWeekday = new Intl.DateTimeFormat('zh-CN', { weekday: 'long' });
    const clockTime = new Intl.DateTimeFormat('zh-CN', {
      hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
    });
    const shapes = {
      wechat: 'M21 11a9 8 0 0 1-9 8 10 10 0 0 1-4-.8L3 20l1.5-4.6A8 8 0 0 1 3 11a9 8 0 0 1 18 0ZM8 11h.1M12 11h.1M16 11h.1',
      brand: 'M6 2.75h8l4 4v12.5a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4.75a2 2 0 0 1 2-2Z M13.5 3v4.5H18 M7.5 14l2.5 2.5 5-5',
      home: 'M3.5 10 12 3l8.5 7v9a1.5 1.5 0 0 1-1.5 1.5h-4.5v-7h-5v7H5A1.5 1.5 0 0 1 3.5 19Z',
      drawings: 'M5 4h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm3 4h5v8m0-4h3m-8 0v4m7 0h1',
      equipment: 'M5 4h14a1 1 0 0 1 1 1v14a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1Zm-1 5h16M4 14.5h16M10 9v11',
      lookup: 'M18 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0ZM16 15l5 6M8 10h6m-3-3v6',
      history: 'M4 12a8 8 0 1 1 2.3 5.7M4 12V6m0 6h6m2-5v5l3 2',
      files: 'M3 6a1.5 1.5 0 0 1 1.5-1.5H9l2 2h8.5A1.5 1.5 0 0 1 21 8v10a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18V6Z M3 10h18',
      native: 'M13 5h6v6m0-6-8 8m6 0v5a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h5',
      upload: 'M12 15V4m-4 4 4-4 4 4M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4',
      download: 'M12 4v12m-4-4 4 4 4-4M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3',
      update: 'M20 7v5h-5M4 17v-5h5m-5 0a8 8 0 0 1 13.7-5.6L20 9m-16 6 2.3 2.6A8 8 0 0 0 20 12',
      palette: 'M12 3a9 9 0 1 0 0 18h1a1.5 1.5 0 0 0 1.1-2.5 1.5 1.5 0 0 1 1.1-2.5H17a4 4 0 0 0 4-4 9 9 0 0 0-9-9Z M7.5 11h.01m2-4h.01m5 0h.01m3 3.5h.01',
      arrow: 'M4 12h15m-6-6 6 6-6 6',
    };
    const css = `
      .fc-shell {
        position:fixed; inset:0; width:100%; height:100%; max-width:none; max-height:none;
        margin:0; padding:0; border:0; overflow:hidden; box-sizing:border-box; color-scheme:light;
        font:14px/1.55 "Avenir Next","PingFang SC","Hiragino Sans GB",system-ui,sans-serif;
        -webkit-font-smoothing:antialiased;
        --fc-hover:color-mix(in srgb,var(--fc-accent-bg) 38%,var(--fc-card));
        --fc-success:#175c41; --fc-success-bg:#dbefe3;
        --fc-gold:#774509; --fc-gold-bg:#faeacc;
        --fc-danger:#a12537; --fc-danger-bg:#fbe3e7;
        background:var(--fc-bg); color:var(--fc-fg);
      }
      .fc-shell[open] { display:grid; grid-template:minmax(0,1fr) / minmax(0,1fr); }
      .fc-shell::backdrop { background:transparent; }
      .fc { min-width:0; min-height:0; display:grid; grid-template:minmax(0,1fr) / 218px minmax(0,1fr); }
      .fc *, .fc *::before, .fc *::after { box-sizing:border-box; }
      .fc h1,.fc h2,.fc h3,.fc p { margin:0; }
      .fc h1 { font-size:clamp(29px,3.5vw,43px); font-weight:720; letter-spacing:-.035em; line-height:1.15; }
      .fc h2 { font-size:19px; line-height:1.4; font-weight:680; }
      .fc h3 { font-size:17px; line-height:1.4; font-weight:680; }
      .fc button,.fc input,.fc select { font:inherit; }
      .fc .fc-subtle { color:var(--fc-muted); font-size:13px; line-height:1.65; }
      .fc :is(button,input,select,[tabindex="0"]):focus-visible { outline:2px solid var(--fc-accent); outline-offset:2px; }

      .fc-aside {
        display:flex; flex-direction:column; min-height:0; background:var(--fc-rail);
        color:var(--fc-rail-fg,var(--fc-fg)); border-right:1px solid var(--fc-rail-line,var(--fc-border));
      }
      .fc-chrome { min-height:var(--dsh-frame-top-clearance,42px); flex:none; }
      .fc-brand { display:flex; align-items:center; gap:11px; margin:15px 21px 34px; min-width:0; }
      .fc-brand strong { font-size:22px; font-weight:760; letter-spacing:-.045em; }
      .fc-mark {
        display:grid; place-items:center; flex:none; width:43px; height:43px; border-radius:13px;
        background:var(--fc-accent-bg); color:var(--fc-accent);
      }
      .fc-brand .fc-mark {
        width:39px; height:39px; border-radius:12px;
        background:var(--fc-brand-bg,var(--fc-action)); color:var(--fc-brand-fg,var(--fc-on-action));
      }
      .fc-nav { display:grid; gap:5px; padding:0 13px 5px; overflow:auto; }
      .fc-nav button {
        display:flex; align-items:center; text-align:left; gap:11px; min-height:44px;
        border:1px solid transparent; border-radius:10px; padding:8px 12px;
        color:var(--fc-rail-muted,var(--fc-muted)); background:transparent; cursor:pointer; font-size:14px; font-weight:540;
      }
      .fc-nav button:hover { color:var(--fc-rail-fg,var(--fc-fg)); background:var(--fc-rail-hover,var(--fc-hover)); }
      .fc-nav button[aria-current=page] {
        color:var(--fc-rail-accent,var(--fc-accent)); background:var(--fc-rail-active,var(--fc-accent-bg)); font-weight:690;
      }
      .fc-nav button:focus-visible { outline-color:var(--fc-rail-accent,var(--fc-accent)); outline-offset:-2px; }
      .fc-update { flex:none; margin-top:auto; padding:10px 13px 14px; }
      .fc-update .fc-btn {
        width:100%; color:var(--fc-rail-fg,var(--fc-fg)); background:transparent;
        border-color:var(--fc-rail-line,var(--fc-border));
      }
      .fc-update .fc-btn + .fc-btn { margin-top:6px; }
      .fc-update .fc-btn:hover:not(:disabled) { background:var(--fc-rail-hover,var(--fc-hover)); }
      .fc .fc-update p { font-size:12px; overflow-wrap:anywhere; color:var(--fc-rail-muted,var(--fc-muted)); }
      .fc .fc-update p:not(:empty) { margin:6px 2px 0; max-height:7em; overflow:auto; }
      .fc-main { min-width:0; min-height:0; display:flex; flex-direction:column; }
      .fc-topbar {
        display:flex; flex-wrap:wrap; gap:7px; justify-content:flex-end; align-items:center; padding:7px clamp(18px,3.4vw,44px);
        min-height:max(50px,var(--dsh-frame-top-clearance,0px)); flex:none;
      }
      html:is([data-windows-titlebar],[data-platform="win32"]) .fc-topbar {
        padding-block-start:calc(7px + var(--dsh-frame-chrome-top,var(--dsh-frame-top-clearance,40px)));
      }
      .fc-topbar :is(button,label,select) { -webkit-app-region:no-drag; }
      .fc-theme { position:relative; display:inline-flex; align-items:center; }
      .fc-theme svg { position:absolute; left:10px; pointer-events:none; color:var(--fc-accent); }
      .fc .fc-theme select {
        min-height:35px; padding:6px 8px 6px 32px; border-color:var(--fc-border);
        background:var(--fc-card); font-size:13px; font-weight:610; cursor:pointer;
      }
      .fc-scroll { min-height:0; flex:1; overflow:auto; overscroll-behavior:contain; }
      .fc-content { width:min(100%,1240px); margin:auto; padding:16px clamp(24px,4vw,52px) 52px; }
      .fc-heading { display:grid; gap:9px; margin:12px 0 25px; }
      .fc-title h1:focus { outline:none; }
      .fc-heading p { margin-top:8px; }

      .fc-welcome {
        position:relative; isolation:isolate; overflow:hidden; display:flex; flex-wrap:wrap;
        align-items:center; justify-content:space-between; gap:17px 24px;
        min-height:196px; margin:0 0 21px; padding:32px clamp(24px,4vw,44px);
        border:1px solid color-mix(in srgb,var(--fc-ink) 28%,var(--fc-hero)); border-radius:20px;
        background:linear-gradient(111deg,var(--fc-hero) 10%,var(--fc-hero-end)); color:var(--fc-hero-fg);
      }
      .fc-welcome::before,.fc-welcome::after { content:""; position:absolute; z-index:-1; pointer-events:none; }
      .fc-welcome::before {
        inset:0 0 0 39%; --fc-grid:color-mix(in srgb,var(--fc-ink) 22%,transparent);
        background:
          repeating-linear-gradient(90deg,transparent 0 26px,var(--fc-grid) 26px 27px),
          repeating-linear-gradient(0deg,transparent 0 26px,var(--fc-grid) 26px 27px);
        mask-image:linear-gradient(90deg,transparent,#000 72%);
      }
      .fc-welcome::after {
        right:3%; top:12%; width:32%; height:99%; border:1px solid color-mix(in srgb,var(--fc-ink) 52%,transparent);
        border-radius:14px; transform:rotate(-15deg) translateY(-3%);
        box-shadow:0 0 0 15px color-mix(in srgb,var(--fc-ink) 13%,transparent),0 0 0 30px color-mix(in srgb,var(--fc-ink) 8%,transparent);
      }
      .fc-welcome h1 { font-size:clamp(48px,6.2vw,76px); font-weight:720; line-height:1.03; letter-spacing:-.075em; }
      .fc-welcome p { margin-top:8px; font-size:15px; color:var(--fc-hero-muted); font-weight:500; }
      .fc-welcome-clock {
        display:grid; justify-items:end; gap:6px; margin-inline-start:auto; max-width:100%;
        text-align:end; font-variant-numeric:tabular-nums;
        text-shadow:0 1px 6px var(--fc-hero);
      }
      .fc-welcome-clock-date {
        display:flex; flex-wrap:wrap; justify-content:flex-end; gap:2px 10px;
        color:var(--fc-hero-muted); font-size:14px; font-weight:650;
      }
      .fc-welcome-clock-time { font-size:clamp(28px,5.2vw,58px); line-height:1; font-weight:650; letter-spacing:-.035em; }
      .fc-home-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:16px; margin:0 0 30px; }
      .fc-home-lookup { grid-template-columns:repeat(auto-fit,minmax(min(245px,100%),1fr)); }
      .fc-start {
        display:flex; align-items:center; justify-content:space-between; gap:12px;
        text-align:left; min-width:0; width:100%; min-height:116px;
        padding:18px; border:1px solid var(--fc-border); border-radius:16px;
        background:var(--fc-card); color:var(--fc-fg); cursor:pointer;
        box-shadow:0 1px 2px #081a1010;
        transition:background 140ms ease,border-color 140ms ease;
      }
      .fc-start:hover { border-color:var(--fc-accent); background:var(--fc-hover); }
      .fc-start[data-kind=equipment] .fc-mark { color:var(--fc-equipment); background:var(--fc-equipment-bg); }
      .fc-start-head { display:flex; gap:12px; align-items:center; min-width:0; }
      .fc-start-head p { margin-top:4px; }
      .fc-start-arrow { display:flex; flex:none; color:var(--fc-accent); }

      .fc-wechat { display:grid; gap:16px; overflow-wrap:anywhere; }
      .fc-wechat .fc-section-head { margin:0; }
      .fc-wx-row { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:12px; padding-top:14px; border-top:1px solid var(--fc-border); }
      .fc-wx-state { color:var(--fc-muted); font-size:13px; margin-top:5px; }
      .fc-wx-state::before { content:''; display:inline-block; width:8px; height:8px; border-radius:50%; background:currentColor; margin-right:6px; }
      .fc-wx-state[data-on=true]::before { background:#139767; }
      .fc-wx-qr { display:grid; justify-items:center; gap:10px; padding:16px; background:var(--fc-bg); border-radius:12px; }
      .fc-wx-qr img { width:min(240px,100%); image-rendering:pixelated; }
      .fc-card { border:1px solid var(--fc-border); background:var(--fc-card); border-radius:15px; min-width:0; overflow:hidden; }
      .fc-btn {
        display:inline-flex; align-items:center; justify-content:center; gap:7px; min-height:35px;
        cursor:pointer; color:var(--fc-fg); border:1px solid var(--fc-border); background:var(--fc-card);
        border-radius:9px; padding:7px 13px; font-size:13px; font-weight:610;
      }
      .fc-btn:hover:not(:disabled) { background:var(--fc-hover); }
      .fc-btn:disabled { opacity:.48; cursor:default; }
      .fc-btn-primary { color:var(--fc-on-action); background:var(--fc-action); border-color:transparent; }
      .fc-btn-primary:hover:not(:disabled) { background:var(--fc-action-hover); }
      .fc-btn-danger { color:var(--fc-danger); background:var(--fc-danger-bg); border-color:transparent; }
      .fc-btn-danger:hover:not(:disabled) { border-color:var(--fc-danger); background:var(--fc-danger-bg); }
      .fc-body { display:grid; gap:17px; padding:20px; }
      .fc-drop {
        display:grid; justify-items:center; gap:6px; padding:28px 14px; text-align:center;
        border-radius:12px; background:var(--fc-bg); border:1px dashed var(--fc-control-border);
      }
      .fc-drop[data-active=true] { border-color:var(--fc-accent); background:var(--fc-accent-bg); }
      .fc-drop .fc-btn { margin-top:5px; }
      .fc-drop svg { color:var(--fc-accent); }
      .fc-input { display:grid; gap:7px; font-size:13px; font-weight:650; }
      .fc-targets { display:flex; flex-wrap:wrap; gap:10px 18px; font-size:14px; }
      .fc-targets label { display:flex; align-items:center; gap:6px; cursor:pointer; }
      .fc-targets input { accent-color:var(--fc-accent); width:16px; height:16px; }
      .fc input[type=text],.fc select {
        min-width:0; width:100%; border-radius:9px; border:1px solid var(--fc-control-border);
        background:var(--fc-bg); color:inherit; padding:8px 11px; font-size:14px;
      }
      .fc input::placeholder { color:var(--fc-muted); }
      .fc-files { display:grid; gap:4px; margin:0; padding:0; max-height:140px; overflow:auto; list-style:none; font-size:13px; }
      .fc-files li { display:flex; align-items:center; gap:8px; justify-content:space-between; padding:5px 9px 5px 11px; border:1px solid var(--fc-border); border-radius:8px; }
      .fc-files span,.fc-history strong { overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
      .fc-files button { color:var(--fc-muted); border:0; background:transparent; cursor:pointer; font-size:19px; }
      .fc-actions { display:flex; flex-wrap:wrap; align-items:center; justify-content:flex-end; gap:8px; }
      .fc-section-head { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin:0 0 11px; }
      .fc-history { display:grid; }
      .fc-history button {
        display:grid; grid-template-columns:minmax(100px,1.6fr) minmax(82px,1fr) 92px minmax(64px,auto);
        align-items:center; gap:10px; text-align:left; min-width:0; padding:13px 16px; width:100%;
        border:0; border-radius:0; color:inherit; background:transparent; cursor:pointer;
      }
      .fc-history button + button { border-top:1px solid var(--fc-border); }
      .fc-history button:hover,.fc-history button[aria-current=true] { background:var(--fc-hover); }
      .fc-history strong { font-size:14px; }
      .fc-history time,.fc-history .fc-kind { color:var(--fc-muted); font-size:12px; }
      .fc-history .fc-state { justify-self:start; }
      .fc-empty { display:flex; align-items:center; gap:10px; padding:17px 16px; color:var(--fc-muted); font-size:13px; }
      .fc-empty svg { color:var(--fc-accent); flex:none; }
      .fc-result { margin-top:18px; }
      .fc-result-head { display:flex; flex-wrap:wrap; justify-content:space-between; gap:9px; align-items:start; }
      .fc-state { font-size:12px; font-weight:630; padding:4px 8px; border-radius:7px; background:var(--fc-bg); white-space:nowrap; }
      .fc-state[data-state=completed] { color:var(--fc-success); background:var(--fc-success-bg); }
      .fc-state[data-state=paused],.fc-state[data-state=review],.fc-state[data-state=partial],.fc-state[data-state=preview] { color:var(--fc-gold); background:var(--fc-gold-bg); }
      .fc-state[data-state=failed] { color:var(--fc-danger); background:var(--fc-danger-bg); }
      .fc-error { margin-bottom:14px !important; border-left:2px solid var(--fc-danger); padding-left:10px; color:var(--fc-danger); line-height:1.55; overflow-wrap:anywhere; }
      .fc-warn { margin-bottom:14px !important; border-left:2px solid var(--fc-gold); padding:8px 12px; border-radius:0 8px 8px 0; background:var(--fc-gold-bg); color:var(--fc-gold); font-size:13px; line-height:1.55; overflow-wrap:anywhere; }
      .fc-counts,.fc-outputs { display:flex; flex-wrap:wrap; gap:8px; }
      .fc-counts span { padding:5px 9px; border-radius:7px; background:var(--fc-bg); font-size:12px; color:var(--fc-muted); }
      .fc-outputs { justify-content:flex-start; }
      .fc-outputs button { max-width:100%; text-align:left; overflow-wrap:anywhere; }
      .fc-table { border:1px solid var(--fc-border); border-radius:9px; overflow:auto; max-height:360px; }
      .fc-table table { width:100%; border-collapse:collapse; font-size:13px; }
      .fc-table th,.fc-table td { min-width:74px; padding:9px 11px; text-align:left; vertical-align:top; }
      .fc-table th { position:sticky; top:0; background:var(--fc-bg); white-space:nowrap; }
      .fc-table tbody tr + tr { border-top:1px solid var(--fc-border); }
      .fc-review { display:grid; gap:8px; max-height:400px; overflow:auto; }
      .fc-review label { display:grid; grid-template-columns:1fr minmax(135px,.7fr); gap:8px; align-items:center; font-size:13px; }
      .fc details ul { margin:8px 0 0; padding-left:20px; font-size:13px; line-height:1.65; overflow-wrap:anywhere; }

      .fc-current {
        display:grid; gap:13px; margin-bottom:15px; padding:18px 20px;
        border-color:color-mix(in srgb,var(--fc-accent) 28%,var(--fc-border));
        background:color-mix(in srgb,var(--fc-accent-bg) 22%,var(--fc-card));
      }
      .fc-current-head { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; }
      .fc-current-head h2 { margin-top:2px; font-size:clamp(19px,2.7vw,28px); overflow-wrap:anywhere; }
      .fc-current .fc-state { font-size:13px; }
      .fc-current .fc-btn { min-height:39px; }
      .fc-current .fc-btn svg { flex:none; }
      .fc-current-active {
        --fc-activity-bg:color-mix(in srgb,#101927 86%,var(--fc-action));
        --fc-activity-light:color-mix(in srgb,var(--fc-action) 57%,#fff);
        --fc-activity-line:color-mix(in srgb,var(--fc-activity-light) 61%,transparent);
        position:relative; isolation:isolate; min-height:220px; grid-template-rows:1fr auto;
        padding:22px clamp(18px,3vw,32px); color:#f8faff; background:var(--fc-activity-bg);
        border-color:color-mix(in srgb,var(--fc-activity-light) 42%,var(--fc-activity-bg));
      }
      .fc-current-active::after {
        content:""; position:absolute; inset:0; z-index:-1; pointer-events:none;
        background:linear-gradient(96deg,var(--fc-activity-bg) 4%,color-mix(in srgb,var(--fc-activity-bg) 85%,transparent) 36%,transparent 82%);
      }
      .fc-activity-field {
        --fc-activity-grid:color-mix(in srgb,var(--fc-activity-light) 16%,transparent);
        position:absolute; inset:0; z-index:-2; overflow:hidden; pointer-events:none;
        background:
          repeating-linear-gradient(0deg,transparent 0 21px,var(--fc-activity-grid) 21px 22px),
          repeating-linear-gradient(90deg,transparent 0 21px,var(--fc-activity-grid) 21px 22px),
          radial-gradient(ellipse at 78% 52%,color-mix(in srgb,var(--fc-activity-light) 25%,transparent),transparent 67%);
      }
      .fc-activity-field::after {
        content:""; position:absolute; inset:0;
        background:linear-gradient(103deg,transparent 25%,
          color-mix(in srgb,var(--fc-activity-light) 12%,transparent) 37%,
          color-mix(in srgb,var(--fc-activity-light) 38%,transparent) 49%,
          color-mix(in srgb,var(--fc-activity-light) 82%,transparent) 55%,
          color-mix(in srgb,var(--fc-activity-light) 32%,transparent) 59%,transparent 74%);
        animation:fc-activity-sweep 2.8s ease-in-out infinite alternate;
      }
      .fc-activity-sheet {
        position:absolute; inset:17% clamp(22px,7%,72px) 16% auto; width:40%; max-width:365px;
        border:1px solid var(--fc-activity-line); border-radius:6px; transform:rotate(-8deg);
        background:color-mix(in srgb,var(--fc-activity-light) 11%,var(--fc-activity-bg));
        box-shadow:0 0 26px color-mix(in srgb,var(--fc-activity-light) 18%,transparent);
        animation:fc-activity-sheet 2.8s ease-in-out infinite alternate;
      }
      .fc-activity-sheet::before {
        content:""; position:absolute; inset:7px -10px -8px 8px; z-index:-1; border-radius:6px;
        border:1px solid color-mix(in srgb,var(--fc-activity-light) 34%,transparent);
      }
      .fc-activity-plan {
        position:absolute; inset:13% 11%; border:1px solid var(--fc-activity-line);
        background:
          linear-gradient(var(--fc-activity-line) 0 0) 34% 0 / 1px 100%,
          linear-gradient(var(--fc-activity-line) 0 0) 68% 0 / 1px 59%,
          linear-gradient(var(--fc-activity-line) 0 0) 0 43% / 34% 1px,
          linear-gradient(var(--fc-activity-line) 0 0) 100% 59% / 66% 1px,
          linear-gradient(var(--fc-activity-line) 0 0) 84% 100% / 1px 41%;
        background-repeat:no-repeat;
      }
      .fc-activity-sheet[data-kind=equipment] .fc-activity-plan {
        background:
          linear-gradient(color-mix(in srgb,var(--fc-activity-light) 27%,transparent) 0 0) 0 0 / 100% 16% no-repeat,
          repeating-linear-gradient(0deg,transparent 0 calc(17% - 1px),var(--fc-activity-line) calc(17% - 1px) 17%),
          linear-gradient(var(--fc-activity-line) 0 0) 36% 0 / 1px 100% no-repeat,
          linear-gradient(var(--fc-activity-line) 0 0) 66% 0 / 1px 100% no-repeat,
          linear-gradient(var(--fc-activity-line) 0 0) 82% 0 / 1px 100% no-repeat;
      }
      .fc-current-active .fc-current-head { flex-direction:column; align-items:flex-start; justify-content:flex-start; }
      .fc-current-active .fc-subtle { color:#e2eafa; text-shadow:0 1px 6px var(--fc-activity-bg); }
      .fc-current-active h2 { text-shadow:0 2px 10px var(--fc-activity-bg); }
      .fc-current-active .fc-state {
        position:relative; display:inline-flex; align-items:center; gap:9px; padding:5px 13px;
        border-radius:999px; background:var(--fc-activity-light); color:#101927;
        font-size:15px; font-weight:760;
        box-shadow:0 0 18px color-mix(in srgb,var(--fc-activity-light) 39%,transparent);
      }
      .fc-current-active .fc-state::before {
        content:""; flex:none; width:8px; height:8px; border-radius:50%; background:currentColor;
        box-shadow:0 0 0 3px color-mix(in srgb,currentColor 19%,transparent);
      }
      .fc-current-active .fc-state::after {
        content:""; position:absolute; inset:-2px; border:2px solid var(--fc-activity-light);
        border-radius:inherit; pointer-events:none;
        animation:fc-activity-signal 1.65s ease-out infinite;
      }
      .fc-current-active .fc-btn {
        color:#f8faff; background:var(--fc-activity-bg); border-color:var(--fc-activity-line);
      }
      .fc-current-active .fc-btn:hover { background:color-mix(in srgb,var(--fc-activity-light) 18%,var(--fc-activity-bg)); }
      .fc-current-active .fc-btn:focus-visible { outline-color:var(--fc-activity-light); }
      @keyframes fc-activity-sweep { from { transform:translateX(-58%); } to { transform:translateX(63%); } }
      @keyframes fc-activity-sheet {
        from { transform:translateY(-6px) rotate(-9deg); }
        to { transform:translateY(7px) rotate(-5deg); }
      }
      @keyframes fc-activity-signal {
        from { opacity:.83; transform:scale(1); }
        to { opacity:0; transform:scale(1.23,1.5); }
      }
      @media (max-width:650px) {
        .fc-current-active { min-height:225px; }
        .fc-activity-sheet { inset:22% 15px 19% auto; width:54%; }
        .fc-current-active::after {
          background:linear-gradient(96deg,var(--fc-activity-bg) 0%,color-mix(in srgb,var(--fc-activity-bg) 73%,transparent) 41%,transparent 98%);
        }
      }
      .fc-notice { color:var(--fc-success); margin-bottom:13px !important; overflow-wrap:anywhere; }

      .fc-file-manager { display:grid; gap:12px; }
      .fc-file-toolbar { margin:0; padding:12px 14px; }
      .fc-file-toolbar .fc-actions { justify-content:flex-start; }
      .fc .fc-file-group summary {
        padding:11px 14px; font-weight:650; cursor:pointer; overflow-wrap:anywhere;
      }
      .fc-file-group summary span { margin-inline-start:8px; color:var(--fc-muted); font-size:12px; font-weight:500; }
      .fc-file-group[open] summary { border-bottom:1px solid var(--fc-border); }
      .fc-file-row {
        display:grid; grid-template-columns:auto minmax(0,1fr) auto; align-items:start; gap:10px;
        padding:8px 14px; min-height:38px; cursor:pointer;
      }
      .fc-file-row + .fc-file-row { border-top:1px solid var(--fc-border); }
      .fc-file-row:has(input:checked) { background:var(--fc-hover); }
      .fc-file-row input { accent-color:var(--fc-accent); margin:4px 0 0; }
      .fc-file-row strong,.fc-file-row small { display:block; overflow-wrap:anywhere; }
      .fc-file-row small { color:var(--fc-muted); font-size:12px; }
      .fc-confirm {
        width:min(440px,calc(100% - 24px)); max-height:calc(100% - 24px);
        padding:20px; border:1px solid var(--fc-border); border-radius:15px;
        color:var(--fc-fg); background:var(--fc-card); font:inherit;
      }
      .fc-confirm::backdrop { background:#15151d77; }
      .fc-confirm p { margin:10px 0 16px; }
      .fc-confirm summary { cursor:pointer; font-weight:650; }
      .fc-confirm .fc-confirm-files { max-height:210px; overflow:auto; }
      .fc-confirm .fc-clean-choice { display:flex; align-items:flex-start; gap:8px; margin:12px 0; cursor:pointer; }
      .fc-confirm .fc-clean-choice input { margin:4px 0 0; accent-color:var(--fc-accent); }
      .fc-confirm .fc-actions { margin-top:16px; }

      @media (max-width:850px) { .fc { grid-template-columns:160px minmax(0,1fr); } .fc-content { padding-top:12px; } }
      @media (max-width:650px) {
        .fc { grid-template-columns:76px minmax(0,1fr); }
        .fc-brand { justify-content:center; margin:14px 8px 24px; } .fc-brand strong { display:none; }
        .fc-nav { padding:0 6px; } .fc-nav button { flex-direction:column; gap:3px; padding:7px 1px; font-size:11px; }
        .fc-update { padding-inline:6px; } .fc-update .fc-btn { padding-inline:3px; }
        .fc-home-grid { grid-template-columns:minmax(0,1fr); } .fc-start { min-height:96px; }
        .fc-welcome { min-height:150px; padding:24px; } .fc-welcome::after { right:-18%; width:65%; }
        .fc-history button { grid-template-columns:minmax(0,1fr) auto; } .fc-history .fc-kind,.fc-history time { display:none; }
        .fc-content { padding-inline:14px; } .fc-topbar { padding-inline:14px; }
      }
      @media (max-width:420px) {
        .fc-start { padding:12px; gap:8px; }
        .fc-start-head { gap:8px; }
        .fc-start .fc-mark { width:36px; height:36px; border-radius:10px; }
        .fc-start-arrow svg { width:16px; height:16px; }
      }
      @media (prefers-reduced-motion:reduce) {
        .fc-start { transition:none; }
        .fc-activity-field::after,.fc-activity-sheet,.fc-current-active .fc-state::after { animation:none; }
        .fc-activity-field::after { transform:translateX(26%); }
        .fc-current-active .fc-state::after { opacity:.6; }
      }
    `;

    function icon(key, size = 20) {
      return h('svg', { viewBox: '0 0 24 24', width: size, height: size, fill: 'none', stroke: 'currentColor', strokeWidth: 1.65, strokeLinecap: 'round', strokeLinejoin: 'round', 'aria-hidden': true },
        h('path', { d: shapes[key] }));
    }
    function button(label, action, options = {}) {
      const { primary, danger, ...attrs } = options;
      const style = danger ? ' fc-btn-danger' : primary ? ' fc-btn-primary' : '';
      return h('button', { type: 'button', className: `fc-btn${style}`, onClick: action, ...attrs }, label);
    }
    function table(labels, rows) {
      return h('div', { className: 'fc-table', tabIndex: 0 }, h('table', null,
        h('thead', null, h('tr', null, labels.map(label => h('th', { key: label, scope: 'col' }, label)))),
        h('tbody', null, rows.map((row, index) => h('tr', { key: index }, row.map((value, column) => h('td', { key: column }, value || '—')))))));
    }
    function unwrap(reply) {
      if (!reply?.ok) throw Error(reply?.error?.message || 'DeepSeek Harness 无法执行此操作。');
      return reply.value;
    }
    function readableSize(bytes) {
      return bytes >= 1024 ** 2 ? `${(bytes / 1024 ** 2).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
    }

    function extractWorkspaces(payload, depth = 0) {
      if (!payload || typeof payload !== 'object' || depth > 4) return null;
      if ('ok' in payload) {
        return payload.ok ? extractWorkspaces(payload.value, depth + 1) : null;
      }
      if (Array.isArray(payload)) return payload;
      if (Array.isArray(payload.workspaces)) return payload.workspaces;
      if (Array.isArray(payload.items)) return payload.items;
      if (payload.workspace) return [payload.workspace];
      if (payload.workspaceId) return [payload];
      if (payload.value && typeof payload.value === 'object') {
        return extractWorkspaces(payload.value, depth + 1);
      }
      if (payload.data && typeof payload.data === 'object') {
        return extractWorkspaces(payload.data, depth + 1);
      }
      return null;
    }

    function isBaselineEvent(payload) {
      return payload?.type === 'baseline' || payload?.value?.type === 'baseline';
    }

    async function readWorkspacesViaFollow(followFn) {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 1500);
      let iterator;
      try {
        const stream = await followFn(controller.signal);
        if (stream && typeof stream[Symbol.asyncIterator] === 'function') {
          iterator = stream[Symbol.asyncIterator]();
          for (;;) {
            const { value, done } = await iterator.next();
            if (done) return [];
            const list = extractWorkspaces(value);
            if (list !== null && (list.length || isBaselineEvent(value))) {
              return list;
            }
          }
        }
        return extractWorkspaces(stream) ?? [];
      } catch {
        return [];
      } finally {
        clearTimeout(timer);
        controller.abort();
        await iterator?.return?.().catch?.(() => {});
      }
    }

    function resolveRuntimeAssetUrl(scriptUrl) {
      if (!scriptUrl) return null;
      try {
        const comboIndex = scriptUrl.indexOf('??');
        if (comboIndex !== -1) {
          const base = scriptUrl.slice(0, comboIndex);
          const query = scriptUrl.slice(comboIndex + 2).split('&')[0];
          const entries = query.split(',').map(part => decodeURIComponent(part.trim())).filter(Boolean);
          const match = entries.find(entry => /firecheck-workbench/u.test(entry));
          if (!match) return null;
          const dir = match.replace(/\/client(?:\.js)?$/u, '');
          if (!dir || dir === match) return null;
          return new URL(`${dir.replace(/^\/+/u, '')}/runtime.json`, base).href;
        }
        if (/\/client\.js(?:$|\?)/u.test(scriptUrl)) {
          return new URL('./runtime.json', scriptUrl).href;
        }
      } catch {}
      return null;
    }

    function makeClient(ctx) {
      let sessionRequest;
      async function openWorkspaceSession(targetPath) {
        const { workspace: registered } = unwrap(await ctx.remote.workspace.create({ path: targetPath }));
        const key = sessionStorageKey(targetPath);
        const previous = localStorage.getItem(key);
        if (previous && registered.sessionIds.includes(previous)) return previous;
        const { sessionId } = unwrap(await ctx.remote.session.create({ workspaceId: registered.workspaceId }));
        localStorage.setItem(key, sessionId);
        return sessionId;
      }
      async function discoverFromRuntimeAsset() {
        if (typeof fetch !== 'function') return null;
        const url = resolveRuntimeAssetUrl(pluginScriptUrl);
        if (!url) return null;
        try {
          const response = await fetch(url, { cache: 'no-store' });
          if (!response.ok) return null;
          const data = await response.json();
          return typeof data?.workspace === 'string' && data.workspace ? data.workspace : null;
        } catch {
          return null;
        }
      }
      async function discoverBackendWorkspace(probeSessionId) {
        let sessionId = probeSessionId;
        if (!sessionId) {
          const fromAsset = await discoverFromRuntimeAsset();
          if (fromAsset && fromAsset !== workspace) return fromAsset;
          let workspaces = [];
          if (typeof ctx.remote.workspace.follow === 'function') {
            workspaces = await readWorkspacesViaFollow(ctx.remote.workspace.follow.bind(ctx.remote.workspace));
          }
          if (!workspaces.length && typeof ctx.remote.workspace.list === 'function') {
            workspaces = extractWorkspaces(await ctx.remote.workspace.list()) ?? [];
          }
          for (const item of workspaces) {
            if (item?.sessionIds?.length) { sessionId = item.sessionIds[0]; break; }
          }
          if (!sessionId && workspaces[0]?.workspaceId) {
            sessionId = unwrap(await ctx.remote.session.create({ workspaceId: workspaces[0].workspaceId })).sessionId;
          }
        }
        if (!sessionId) return null;
        const probe = unwrap(await ctx.remote.commands.execute(sessionId, `/firecheck ${JSON.stringify({ action: 'workspace' })}`, []));
        if (probe?.result?.kind !== 'success') return null;
        return JSON.parse(probe.result.text)?.workspace || null;
      }
      async function getSession() {
        if (sessionRequest) return sessionRequest;
        sessionRequest = (async () => {
          try {
            if (!workspace) throw Error('小X工作区尚未配置。');
            return await openWorkspaceSession(workspace);
          } catch (initialError) {
            const discovered = await discoverBackendWorkspace(null).catch(() => null);
            if (!discovered || discovered === workspace) {
              const wrapped = initialError instanceof Error ? initialError : Error(String(initialError));
              wrapped.workspaceMissing = true;
              throw wrapped;
            }
            workspace = discovered;
            localStorage.setItem(workspaceCacheKey, workspace);
            return openWorkspaceSession(workspace);
          }
        })();
        try { return await sessionRequest; }
        catch (error) { sessionRequest = undefined; throw error; }
      }
      async function execute(sessionId, params, updating) {
        const input = JSON.stringify(params);
        if (updating) {
          const result = unwrap(await ctx.remote.commands.execute(sessionId, `/firecheck-update ${input}`, []));
          if (result) return result;
        }
        return unwrap(await ctx.remote.commands.execute(sessionId, `/firecheck ${input}`, []));
      }
      // Buffer only UI event names, so a failed command transport leaves a trace
      // on the next successful request without issuing a second command per click.
      const events = [];
      function track(event, { action, kind, page }) {
        events.push({ event, action, kind, page, time: Date.now() });
        if (events.length > 50) events.shift();
      }
      const invoke = async params => {
        const quiet = ['overview', 'phase', 'list', 'update-status'].includes(params.action)
          || (params.action === 'wechat' && params.op === 'status');
        if (!quiet) track('click', params);
        const pending = events.splice(0);
        try {
          return await request(pending.length ? { ...params, clientEvents: pending } : params);
        } catch (error) {
          if (!error.backend) {
            events.unshift(...pending);
            events.splice(0, Math.max(0, events.length - 50));
            track('client-error', params);
          }
          throw error;
        }
      };
      invoke.track = track;
      async function request(params) {
        const updating = params.action === 'update' || params.action === 'update-status';
        let sessionId = await getSession();
        let execution = await execute(sessionId, params, updating);
        if (!execution) throw Error('小X命令尚未加载。');
        if (execution.result.kind === 'error' && execution.result.text.includes('firecheck 工作区')) {
          const discovered = await discoverBackendWorkspace(sessionId).catch(() => null);
          if (discovered && discovered !== workspace) {
            workspace = discovered;
            localStorage.setItem(workspaceCacheKey, workspace);
            sessionRequest = undefined;
            sessionId = await getSession();
            execution = await execute(sessionId, params, updating);
            if (!execution) throw Error('小X命令尚未加载。');
          }
        }
        if (execution.result.kind === 'error') {
          if (updating && /^未知的小X操作。?$/u.test(execution.result.text)) {
            return { phase: 'restart', message: 'DSH 仍在使用旧版小X。请完全退出 DSH，再重新打开。' };
          }
          throw Object.assign(Error(execution.result.text), { backend: true });
        }
        return JSON.parse(execution.result.text);
      };
      invoke.getWorkspace = () => workspace;
      invoke.setWorkspace = nextPath => {
        const cleaned = typeof nextPath === 'string' ? nextPath.trim().replace(/[\\/]+$/u, '') : '';
        if (!cleaned) throw Error('请输入有效的小X工作区路径。');
        workspace = cleaned;
        localStorage.setItem(workspaceCacheKey, workspace);
        sessionRequest = undefined;
      };
      return invoke;
    }

    function BatchList({ items, selected, pick, busy }) {
      if (!items.length) return h('p', { className: 'fc-card fc-empty' }, icon('history', 18), '暂无批次');
      return h('div', { className: 'fc-card fc-history' }, items.map(entry => h('button', {
        type: 'button', key: entry.id, disabled: busy, 'aria-current': selected === entry.id,
        onClick: () => pick(entry),
      }, h('strong', { title: entry.project }, entry.project), h('span', { className: 'fc-kind' }, operations[entry.kind].nav),
      h('time', { dateTime: entry.createdAt }, dateTime.format(new Date(entry.createdAt))),
      h('span', { className: 'fc-state', 'data-state': entry.status }, statuses[entry.status]))));
    }

    function HomeClock({ isOpen }) {
      const [now, setNow] = useState(() => new Date());
      useEffect(() => {
        if (!isOpen) return;
        const update = () => setNow(new Date());
        update();
        const timer = setInterval(update, 1000);
        return () => clearInterval(timer);
      }, [isOpen]);
      return h('time', { className: 'fc-welcome-clock', dateTime: now.toISOString() },
        h('span', { className: 'fc-welcome-clock-date' },
          h('span', null, clockDate.format(now)), h('span', null, clockWeekday.format(now))),
        h('span', { className: 'fc-welcome-clock-time' }, clockTime.format(now)));
    }

    function Home({ navigate, history, pick, busy, lookupEnabled }) {
      return h(React.Fragment, null,
        h('section', { 'aria-label': '消防资料工具' },
          h('div', { className: lookupEnabled ? 'fc-home-grid fc-home-lookup' : 'fc-home-grid' },
            Object.entries(operations).filter(([key]) => key !== 'lookup' || lookupEnabled).map(([key, item]) => h('button', {
            key, className: 'fc-start', type: 'button', 'data-kind': key, onClick: () => navigate(key),
          }, h('div', { className: 'fc-start-head' }, h('span', { className: 'fc-mark' }, icon(key, 23)),
            h('div', null, h('h3', null, item.label), h('p', { className: 'fc-subtle' }, item.description))),
          h('span', { className: 'fc-start-arrow' }, icon('arrow', 18)))))),
        h('section', { 'aria-labelledby': 'fc-recent-title' }, h('div', { className: 'fc-section-head' },
          h('h2', { id: 'fc-recent-title' }, '最近批次'), button('查看批次记录', () => navigate('history'))),
        h(BatchList, { items: history.slice(0, 5), pick, busy })));
    }

    function downloadButtons(job, busy, download) {
      const artifacts = active.has(job.status) ? [] : job.artifacts ?? [];
      const extensions = artifacts.map(artifact => artifact.split('.').at(-1).toUpperCase());
      return artifacts.map((artifact, index) => {
        const name = artifact.split('/').at(-1);
        const extension = extensions[index];
        const multiple = extensions.indexOf(extension) !== extensions.lastIndexOf(extension);
        const label = multiple ? `下载 ${name}` : `下载 ${extension}`;
        return button(h(React.Fragment, null, icon('download', 16), label), () => download(job, artifact),
          { key: `download:${artifact}`, disabled: busy, primary: true, title: name, 'aria-label': `下载 ${name}` });
      });
    }

    function fastSummary(stats) {
      if (!stats) return '正在准备图纸…';
      const active = stats.inflight == null ? '' : stats.completed === stats.total
        ? ' · 正在整理打包' : ` · AI 处理中 ${stats.inflight} 页`;
      return `已识别 ${stats.completed} / ${stats.total} 页${active} · 缓存 ${stats.cached} 页 · 追加识别 ${stats.reviewed} 页 · 本地复核 ${stats.fallback} 页`;
    }

    function CurrentProject({ job, busy, download, showDetails, focusRef, kind }) {
      if (!job) {
        return h('section', { className: 'fc-card fc-current', 'aria-label': '当前项目' },
          h('h2', null, '当前项目'),
          h('p', { className: 'fc-subtle' }, kind === 'lookup' ? '开始查找后，这里会显示进度和下载入口。' : '暂无当前项目。提交文件后，这里会显示进度和下载入口。'));
      }
      const working = active.has(job.status);
      const downloads = downloadButtons(job, busy, download);
      const message = job.status === 'paused' ? job.message
        : working && job.drawingMode === 'fast' ? fastSummary(job.progress)
        : working && job.progress ? `正在读取 ${job.progress.index} / ${job.progress.total} · ${job.progress.title}`
        : job.status === 'preview' ? '确认设备分类并生成清单后即可下载。'
        : working ? '结果生成后即可下载。' : '当前没有可下载的文件。';
      return h('section', { className: working ? 'fc-card fc-current fc-current-active' : 'fc-card fc-current',
        ref: focusRef, tabIndex: -1, 'aria-label': '当前项目' },
        working ? h('div', { className: 'fc-activity-field', 'aria-hidden': true },
          h('div', { className: 'fc-activity-sheet', 'data-kind': job.kind }, h('div', { className: 'fc-activity-plan' }))) : null,
        h('div', { className: 'fc-current-head' },
          h('div', null, h('p', { className: 'fc-subtle' }, job.drawingMode === 'fast' ? '当前项目 · 极速模式' : '当前项目'), h('h2', null, job.project)),
          h('span', { className: 'fc-state', 'data-state': job.status, role: 'status' }, statuses[job.status])),
        h('div', { className: 'fc-outputs fc-actions' },
          downloads.length ? downloads : h('p', { className: 'fc-subtle' }, message),
          button('查看处理详情', showDetails)));
    }

    function fileKey(batch, file) {
      return JSON.stringify([batch.kind, batch.id, file.path, file.version]);
    }

    function HistoricalFileGroup({ batch, selection, toggle, disabled }) {
      const [expanded, setExpanded] = useState(false);
      const count = batch.files.filter(file => selection.has(fileKey(batch, file))).length;
      return h('details', { className: 'fc-card fc-file-group', onToggle: event => setExpanded(event.currentTarget.open) },
        h('summary', null, batch.project, h('span', null, `${operations[batch.kind].nav} · ${dateTime.format(new Date(batch.createdAt))} · ${batch.files.length} 个文件`, count ? `，已选 ${count} 个` : '')),
        expanded ? h(React.Fragment, null,
          h('label', { className: 'fc-file-row' },
            h('input', { type: 'checkbox', disabled, checked: count === batch.files.length,
              ref: input => { if (input) input.indeterminate = count > 0 && count < batch.files.length; },
              onChange: event => toggle(batch.files.map(file => fileKey(batch, file)), event.target.checked) }),
            h('strong', null, '选择本批次的所有文件')),
          ...batch.files.map(file => {
            const key = fileKey(batch, file);
            return h('label', { className: 'fc-file-row', key },
              h('input', { type: 'checkbox', disabled, checked: selection.has(key),
                onChange: event => toggle([key], event.target.checked) }),
              h('span', null, h('strong', null, file.name), h('small', null, `${file.category} · ${file.path}`)),
              h('small', null, readableSize(file.bytes)));
          })) : null);
    }

    function DeletePreview({ groups, foldersOnly }) {
      const [expanded, setExpanded] = useState(false);
      return h('details', { onToggle: event => setExpanded(event.currentTarget.open) },
        h('summary', null, foldersOnly ? '查看空批次' : '查看所选文件'),
        expanded ? h('ul', { className: 'fc-confirm-files' }, groups.map(batch =>
          h('li', { key: `${batch.kind}:${batch.id}` }, batch.project,
            foldersOnly ? null : h('ul', null, batch.files.map(file =>
              h('li', { key: file.path }, `${file.name} · ${file.category}`)))))) : null);
    }

    function FileManagement({ invoke, onChanged, lockNavigation, running }) {
      const [batches, setBatches] = useState([]);
      const [selection, setSelection] = useState(() => new Set());
      const [loading, setLoading] = useState(true);
      const [deleting, setDeleting] = useState(false);
      const [error, setError] = useState('');
      const [outcome, setOutcome] = useState(null);
      const [confirmation, setConfirmation] = useState(null);
      const confirmDialog = useRef(null);
      const pending = useRef(false);
      const fileListVersion = useRef(0);
      const fileBatches = batches.filter(batch => batch.files.length);
      const emptyBatches = batches.filter(batch => !batch.files.length);
      const keys = fileBatches.flatMap(batch => batch.files.map(file => fileKey(batch, file)));
      const count = selection.size;

      async function refresh() {
        const revision = ++fileListVersion.current;
        setLoading(true); setError('');
        try {
          const next = await invoke({ action: 'files' });
          if (revision !== fileListVersion.current) return;
          const present = new Set(next.flatMap(batch => batch.files.map(file => fileKey(batch, file))));
          setBatches(next);
          setSelection(previous => new Set([...previous].filter(key => present.has(key))));
        } catch (reason) {
          if (revision === fileListVersion.current) setError(reason.message);
        } finally {
          if (revision === fileListVersion.current) setLoading(false);
        }
      }

      useEffect(() => { if (!pending.current) refresh(); }, [running]);
      useLayoutEffect(() => {
        const dialog = confirmDialog.current;
        if (confirmation && !dialog.open) dialog.showModal();
        if (!confirmation && dialog.open) dialog.close();
      }, [confirmation]);

      function toggle(fileKeys, checked) {
        setSelection(previous => {
          const next = new Set(previous);
          for (const key of fileKeys) {
            if (checked) next.add(key);
            else next.delete(key);
          }
          return next;
        });
      }

      function confirmSelection() {
        const groups = fileBatches.map(batch => {
          const files = batch.files.filter(file => selection.has(fileKey(batch, file)));
          return { ...batch, files, clearFolder: files.length === batch.files.length };
        }).filter(batch => batch.files.length);
        setConfirmation({ groups, count, clearFolders: true });
      }

      function confirmEmptyBatches() {
        setConfirmation({
          groups: emptyBatches.map(batch => ({ ...batch, clearFolder: true })),
          count: 0, clearFolders: true,
        });
      }

      async function deleteFiles() {
        if (pending.current || !confirmation) return;
        pending.current = true;
        setDeleting(true); lockNavigation(true); setConfirmation(null); setOutcome(null); setError('');
        let removed = 0;
        const failed = [];
        const removedBatches = [];
        try {
          for (const { kind, id, project, files, clearFolder } of confirmation.groups) {
            const failuresBefore = failed.length;
            for (let offset = 0; offset < files.length; offset += 50) {
              const chunk = files.slice(offset, offset + 50);
              try {
                const result = await invoke({ action: 'trash-files', kind, id,
                  files: chunk.map(({ path, version }) => ({ path, version })) });
                removed += result.deleted.length;
                failed.push(...result.failed.map(file => ({ ...file, project })));
              } catch (reason) {
                failed.push(...chunk.map(({ path }) => ({ path, project, message: reason.message })));
              }
            }
            if (clearFolder && confirmation.clearFolders && failed.length === failuresBefore) {
              try {
                await invoke({ action: 'trash-empty-batch', kind, id });
                removedBatches.push({ kind, id });
              } catch (reason) {
                failed.push({ path: '批次文件夹', project, message: reason.message });
              }
            }
          }
          setSelection(new Set());
          setOutcome({ removed, cleared: removedBatches.length, failed });
          await refresh();
          await onChanged(removedBatches);
        } catch (reason) {
          setError(reason.message);
        } finally {
          pending.current = false;
          setDeleting(false); lockNavigation(false);
        }
      }

      return h('section', { className: 'fc-file-manager', 'aria-label': '历史文件', 'aria-busy': loading || deleting },
        h('div', { className: 'fc-card fc-section-head fc-file-toolbar' },
          h('div', { className: 'fc-actions' },
            button(count && count === keys.length ? '取消全选' : '全选所有文件',
              () => setSelection(count === keys.length ? new Set() : new Set(keys)), { disabled: loading || deleting || !keys.length }),
            button(count ? `删除所选文件（${count}）` : '删除所选文件', confirmSelection, { danger: true, disabled: loading || deleting || !count }),
            emptyBatches.length ? button(`清理空批次（${emptyBatches.length}）`, confirmEmptyBatches, { disabled: loading || deleting }) : null,
            button('刷新', refresh, { disabled: loading || deleting })),
          h('p', { className: 'fc-subtle', role: 'status' }, deleting ? '正在将文件移到废纸篓…'
            : loading ? '正在读取历史文件…' : `共 ${keys.length} 个文件，已选 ${count} 个`)),
        h('p', { className: 'fc-subtle' }, running
          ? '正在处理的批次将在处理结束后纳入文件管理。删除仅涉及小X保存的文件。'
          : '可管理小X保存的原件副本、整理结果和原图预览。'),
        error ? h('p', { className: 'fc-error', role: 'alert' }, error) : null,
        outcome ? h('div', { className: 'fc-card fc-body', role: 'status' },
          h('p', null, outcome.removed || outcome.cleared
            ? `已将 ${[outcome.removed ? `${outcome.removed} 个文件` : '', outcome.cleared ? `${outcome.cleared} 个批次文件夹` : ''].filter(Boolean).join('和')}移到废纸篓。`
            : '本次没有文件或批次移到废纸篓。', outcome.failed.length ? ` ${outcome.failed.length} 项未删除。` : ''),
          outcome.failed.length ? h('details', null, h('summary', null, '查看未删除的文件'),
            h('ul', null, outcome.failed.map((file, index) =>
              h('li', { key: index }, `${file.project} · ${file.path} — ${file.message}`)))) : null) : null,
        !loading && !keys.length && !error ? h('p', { className: 'fc-card fc-empty' }, icon('files', 18),
          emptyBatches.length ? '历史文件已清空，可以清理剩余的批次文件夹。' : '暂无历史文件') : null,
        ...fileBatches.map(batch => h(HistoricalFileGroup, {
          key: `${batch.kind}:${batch.id}`, batch, selection, toggle, disabled: loading || deleting,
        })),
        h('dialog', { className: 'fc-confirm', ref: confirmDialog, 'aria-labelledby': 'fc-delete-title',
          onCancel: event => { event.preventDefault(); event.stopPropagation(); setConfirmation(null); },
          onClose: event => event.stopPropagation() },
          confirmation ? h(React.Fragment, null,
            h('h2', { id: 'fc-delete-title' }, confirmation.count
              ? `将 ${confirmation.count} 个文件移到废纸篓？`
              : `将 ${confirmation.groups.length} 个空批次文件夹移到废纸篓？`),
            h('p', null, confirmation.count
              ? '移除原件副本后，重新整理时可能需要重新导入。'
              : '对应的批次记录会随文件夹移到废纸篓。'),
            confirmation.count && confirmation.groups.some(batch => batch.clearFolder)
              ? h('label', { className: 'fc-clean-choice' },
                h('input', { type: 'checkbox', checked: confirmation.clearFolders,
                  onChange: event => setConfirmation({ ...confirmation, clearFolders: event.target.checked }) }),
                h('span', null, '一并清除已清空的批次文件夹和批次记录')) : null,
            h(DeletePreview, { groups: confirmation.groups, foldersOnly: !confirmation.count }),
            h('div', { className: 'fc-actions' },
              button('取消', () => setConfirmation(null), { autoFocus: true }),
              button('移到废纸篓', deleteFiles, { danger: true }))) : null));
    }

    const wechatStatus = {
      offline: '未连接', loading: '正在获取二维码…', waiting: '等待本人微信扫码', scanned: '已扫码，请在手机上确认',
      pin: '请填写微信显示的数字', online: '已连接', paused: '已暂停', retry: '网络异常，正在重连',
      expired: '二维码或登录已失效，请重新扫码', mismatch: '微信账号不匹配，请使用原账号',
      error: '连接异常，请重试或检查本机配置',
    };

    function Wechat({ invoke, isOpen }) {
      const [data, setData] = useState(null);
      const [busy, setBusy] = useState(false);
      const [error, setError] = useState('');
      const [pin, setPin] = useState('');
      const [confirm, setConfirm] = useState(false);
      const serial = useRef(0);
      useEffect(() => {
        if (!isOpen || busy) return;
        const id = ++serial.current;
        let timer;
        async function refresh() {
          try {
            const value = await invoke({ action: 'wechat', op: 'status' });
            if (serial.current !== id) return;
            setData(value);
            timer = setTimeout(refresh, value.qr ? 1200 : 4500);
          } catch (reason) {
            if (id === serial.current) setError(reason.message);
          }
        }
        refresh();
        return () => { clearTimeout(timer); serial.current++; };
      }, [invoke, isOpen, busy]);

      async function act(op, args = {}) {
        serial.current++;
        setBusy(true); setError(''); setConfirm(false);
        try {
          const result = await invoke({ action: 'wechat', op, ...args });
          setData(result);
        }
        catch (reason) { setError(reason.message); }
        finally { setBusy(false); setPin(''); }
      }
      if (!data) return h('div', { role: 'status', className: 'fc-card fc-empty' }, error || '正在读取连接状态…',
        error ? button('重试', () => act('status'), { disabled: busy }) : null);
      const { status, qr, bound, roots } = data;
      const needScreen = !!data.screenAccess && data.screenAccess !== 'allowed';
      const needAccess = data.finderAccess === false || data.finderAccess === 'unknown';
      const reconnect = ['expired', 'error', 'mismatch'].includes(status);
      return h('div', { className: 'fc-wechat' },
        error ? h('p', { role: 'alert', className: 'fc-error' }, error) : null,
        h('section', { className: 'fc-card fc-body' },
          h('div', { className: 'fc-section-head' },
            h('div', null, h('h2', null, '微信 ClawBot'),
              h('p', { role: 'status', className: 'fc-wx-state', 'data-on': status === 'online' }, wechatStatus[status])),
            h('div', { className: 'fc-actions' },
              (!bound || reconnect) && !qr ? button(reconnect ? '重新扫码' : '连接微信', () => act('connect'), { primary: true, disabled: busy }) : null,
              bound && !qr && !reconnect ? button(status === 'paused' ? '恢复服务' : '暂停服务',
                () => act(status === 'paused' ? 'resume' : 'pause'), { disabled: busy, primary: status === 'paused' }) : null,
              bound ? button('解除绑定', () => setConfirm(true), { disabled: busy })
                : qr ? button('取消连接', () => act('unbind'), { disabled: busy }) : null)),
          confirm ? h('div', { className: 'fc-wx-row' },
            h('p', null, '清除本机登录、授权和微信任务关联。已下载的文件和小 X 批次会保留。'),
            h('div', { className: 'fc-actions' }, button('取消', () => setConfirm(false)),
              button('确认解绑', () => act('unbind'), { danger: true, disabled: busy }))) : null,
          qr ? h('div', { className: 'fc-wx-qr' },
            h('img', { src: qr, alt: '本人微信 ClawBot 绑定二维码' }),
            status === 'pin' ? h('div', { className: 'fc-actions' },
              h('input', { type: 'password', inputMode: 'numeric', maxLength: 10, value: pin, 'aria-label': '手机验证码',
                onChange: e => setPin(e.target.value.replace(/\D/gu, '')) }),
              button('验证', () => act('pin', { pin }), { primary: true, disabled: busy || pin.length < 4 })) : null,
            h('p', { className: 'fc-subtle' }, '请用本人微信扫描，勿分享二维码。')) : null,
          h('p', { className: 'fc-subtle' }, bound
            ? '在微信回复“菜单”查看指令。电脑需保持唤醒并运行 DSH。自然语言消息、编辑所需的文档文字及识别所需的图块会发送给 DeepSeek。'
            : '扫码后仅接受绑定微信的私聊。可在手机上查找文件、接收截图、整理图纸和生成设备清单。'),
          bound && !qr && (needScreen || needAccess) ? h('div', { className: 'fc-wx-row' },
            h('div', { className: 'fc-warn', role: 'status' },
              needScreen ? h('p', null, data.screenAccess === 'denied'
                ? '截屏需要系统授权。请在系统设置 → 隐私与安全性 → 屏幕与系统录音中允许 DeepSeek Harness，随后完全退出并重开。'
                : '未能检测系统截屏权限，请检查本机 Python 环境。') : null,
              needAccess ? h('p', null, data.finderAccess === false
                ? '访达翻页需要在系统设置 → 隐私与安全性 → 辅助功能中允许 DeepSeek Harness。'
                : '未检测到访达截图组件，请重新运行本机安装脚本。') : null),
            h('div', { className: 'fc-actions' },
              needScreen ? button('申请截屏权限', () => act('request-screen'), { disabled: busy }) : null,
              data.finderAccess === false ? button('申请辅助功能', () => act('request-access'), { disabled: busy }) : null,
              button('重新检测权限', () => act('check-screen'), { disabled: busy }))) : null),
        bound && !qr ? h(React.Fragment, null,
          h('section', { className: 'fc-card fc-body' },
            h('div', { className: 'fc-section-head' }, h('h2', null, '授权文件夹 · ' + roots.length),
              button('＋ 添加文件夹', () => act('add'), { primary: true, disabled: busy })),
            h('p', { className: 'fc-subtle' }, '添加文件夹即允许本人微信查找、发送、截图、复制文件和处理图纸与清单。复制前需在微信确认，不覆盖同名文件。'),
            roots.map((root, i) => h('div', { key: root.id, className: 'fc-wx-row' },
              h('strong', null, (i + 1) + ' · ' + root.path),
              button('移除', () => act('remove', { id: root.id }), { disabled: busy }))),
            h('div', { className: 'fc-wx-row' },
              h('div', null,
                h('strong', null, '微信收件箱' + (Number.isInteger(data.inboxCount) ? ' · ' + data.inboxCount + ' 个文件' : '')),
                h('p', { className: 'fc-subtle' }, '保存微信附件和文档修改版。打开后可删除不再需要的文件。')),
              button('打开收件箱', () => act('open-inbox'), { disabled: busy }))),
          h('section', { className: 'fc-card fc-body' }, h('h2', null, '最近活动'),
            data.events.slice(0, 10).map((item, i) => h('p', { key: i, className: 'fc-subtle' },
              dateTime.format(new Date(item.time)) + '　' + item.text)))) : null);
    }

    function WorkbenchUpdate({ invoke, isOpen, disabled, home }) {
      const [exporting, setExporting] = useState(false);
      const [message, setMessage] = useState('');
      async function exportLogs() {
        setExporting(true);
        setMessage('');
        try {
          const { folder, shown, name } = await invoke({ action: 'export-logs' });
          setMessage(shown ? '已导出到' + folder + '，请将选中的文件发给开发者。'
            : '请将' + folder + '中的「' + name + '」发给开发者。');
        } catch (error) {
          setMessage('导出失败。' + error.message);
        } finally { setExporting(false); }
      }
      const [status, setStatus] = useState(null);
      const phase = status?.phase;
      const updating = phase === 'checking' || phase === 'installing';
      const shouldCheck = status === null || updating;
      useEffect(() => {
        if (!isOpen || (!home && !updating) || !shouldCheck) return;
        let stopped = false;
        let timer;
        async function check() {
          try {
            const result = await invoke({ action: 'update-status' });
            if (stopped) return;
            setStatus(result);
            if (result.phase === 'checking' || result.phase === 'installing') timer = setTimeout(check, 1000);
          } catch (error) {
            if (!stopped) setStatus({ phase: 'error', message: error.message });
          }
        }
        timer = setTimeout(check, 350);
        return () => { stopped = true; clearTimeout(timer); };
      }, [invoke, isOpen, shouldCheck, home, updating]);

      async function update() {
        setStatus({ version: status?.version, phase: 'requesting', message: '正在检查 GitHub 更新…' });
        try { setStatus(await invoke({ action: 'update' })); }
        catch (error) { setStatus({ version: status?.version, phase: 'error', message: error.message }); }
      }

      return h('div', { className: 'fc-update' },
        button(h(React.Fragment, null, icon('download', 15), exporting ? '正在导出…' : '导出日志'), exportLogs, {
          disabled: exporting, title: '导出最近 48 小时的诊断日志',
        }),
        home ? button(h(React.Fragment, null, icon('update', 15), '更新'), update, {
          disabled: disabled || updating || phase === 'requesting' || phase === 'restart',
        }) : null,
        message ? h('p', { role: 'status' }, message) : null,
        home && status?.version ? h('p', null, `当前版本 v${status.version}`) : null,
        home ? h('p', { role: 'status' }, status?.message || null) : null);
    }

    function Workbench({ invoke, toNative, isOpen, theme, changeTheme }) {
      const [page, setPage] = useState('home');
      const [drafts, setDrafts] = useState({});
      const [{ history, current, running, drawingBatches }, setOverview] = useState({ history: [], current: {}, running: false });
      const lookupEnabled = Array.isArray(drawingBatches);
      const [historyJob, setHistoryJob] = useState(null);
      const [classifications, setClassifications] = useState({});
      const [busy, setBusy] = useState(false);
      const [deletingFiles, setDeletingFiles] = useState(false);
      const [drag, setDrag] = useState(false);
      const [error, setError] = useState('');
      const [notice, setNotice] = useState('');
      const [workspaceMissing, setWorkspaceMissing] = useState(false);
      const [workspaceDraft, setWorkspaceDraft] = useState(() => invoke.getWorkspace?.() ?? workspace);
      const modeKey = 'firecheck-drawing-mode';
      const [drawingMode, setDrawingMode] = useState(() => localStorage.getItem(modeKey) === 'fast' ? 'fast' : 'standard');
      const workspaceFileInput = useRef(null);
      const heading = useRef(null);
      const scroller = useRef(null);
      const fileInput = useRef(null);
      const resultRef = useRef(null);
      const currentRef = useRef(null);
      const pendingFocus = useRef(null);
      const refreshVersion = useRef(0);
      const trackedJobs = useRef({});
      const operation = operations[page];
      const job = operation ? current[page] : historyJob;
      const { project: projectOverride, files } = drafts[page] ?? emptyDraft;
      const project = projectOverride ?? suggestProject(files, page);
      const { sourceId = '', targets = lookupTargets, extra = '', scope = '' } = drafts.lookup ?? {};
      const terms = [...targets, extra.trim()].filter(Boolean).join('、');
      const selectedSource = drawingBatches?.find(entry => entry.id === sourceId);
      const systems = classifications[job?.id] ?? {};

      async function refresh() {
        const revision = ++refreshVersion.current;
        const overview = await invoke({ action: 'overview', tracked: trackedJobs.current });
        if (revision !== refreshVersion.current) return;
        trackedJobs.current = Object.fromEntries(Object.entries(overview.current)
          .filter(([, entry]) => entry).map(([kind, entry]) => [kind, entry.id]));
        setOverview(overview);
        setWorkspaceMissing(false);
        setHistoryJob(previous => {
          if (!previous) return previous;
          const latest = overview.current[previous.kind];
          return latest?.id === previous.id ? latest : previous;
        });
      }
      function handleError(reason) {
        if (reason?.workspaceMissing) {
          setWorkspaceMissing(true);
          setWorkspaceDraft(invoke.getWorkspace?.() ?? workspace);
        }
        setError(reason?.message || String(reason));
      }
      async function applyWorkspacePath(nextPath) {
        setBusy(true); setError(''); setNotice('');
        try {
          invoke.setWorkspace?.(nextPath);
          await refresh();
          setNotice(`已连接到工作区：${invoke.getWorkspace?.() ?? nextPath}`);
        } catch (reason) {
          handleError(reason);
        } finally {
          setBusy(false);
        }
      }
      function pickWorkspaceFile(raw) {
        const chosen = Array.from(raw ?? [])[0];
        if (!chosen) return;
        const fullPath = window.__DSH_HOST_PATHS__?.pathFor?.(chosen);
        if (!fullPath) { setError('选取本机目录需要 DeepSeek Harness 桌面版。'); return; }
        const dir = fullPath.replaceAll('\\', '/').replace(/\/[^/]+$/u, '').replace(/\/(?:panel|processors|rules|tests)(?:\/.*)?$/u, '');
        if (dir) {
          setWorkspaceDraft(dir);
          applyWorkspacePath(dir);
        }
      }
      useEffect(() => {
        if (isOpen) refresh().catch(handleError);
      }, [isOpen]);
      useEffect(() => {
        if (!isOpen || !running) return;
        let stopped = false;
        let timer;
        async function check() {
          try {
            await refresh();
          } catch (reason) {
            if (!stopped) setError(reason.message);
          } finally {
            if (!stopped) timer = setTimeout(check, 1500);
          }
        }
        timer = setTimeout(check, 550);
        return () => { stopped = true; clearTimeout(timer); };
      }, [isOpen, running]);
      useEffect(() => {
        if (!isOpen) return;
        const target = pendingFocus.current === 'current' ? currentRef.current
          : pendingFocus.current === 'results' ? resultRef.current : null;
        pendingFocus.current = null;
        if (target) {
          target.focus();
        } else {
          scroller.current?.scrollTo({ top: 0 });
          heading.current?.focus({ preventScroll: true });
        }
      }, [page, isOpen, job?.id]);

      function updateDraft(kind, values) {
        setDrafts(previous => ({ ...previous, [kind]: { ...(previous[kind] ?? emptyDraft), ...values } }));
      }
      function setSystem(batchId, row, value) {
        setClassifications(previous => ({ ...previous, [batchId]: { ...previous[batchId], [row]: value } }));
      }
      function navigate(next) {
        invoke.track?.('navigation', { page: next });
        setPage(next); setDrag(false); setError(''); setNotice('');
      }
      function addFiles(raw) {
        if (busy) return;
        const chosen = Array.from(raw);
        if (!chosen.length) return;
        function invalid(message) {
          invoke.track?.('client-error', { page, action: 'start' });
          setError(message);
        }
        if (!window.__DSH_HOST_PATHS__?.pathFor) { invalid('选取本机文件需要 DeepSeek Harness 桌面版。'); return; }
        const allowed = new Set(operation.accept.split(','));
        const items = [];
        for (const file of chosen) {
          const dot = file.name.lastIndexOf('.');
          const extension = dot > 0 ? file.name.slice(dot).toLowerCase() : '';
          if (!allowed.has(extension)) { invalid(`此工作流不支持 ${file.name}。`); return; }
          const path = window.__DSH_HOST_PATHS__.pathFor(file);
          if (!path) { invalid('请选择磁盘上的文件。'); return; }
          items.push({ name: file.name, path, bytes: file.size });
        }
        const list = [...new Map([...files, ...items].map(file => [file.path, file])).values()];
        updateDraft(page, { files: list });
        setError('');
      }

      async function action(params, onResult) {
        setBusy(true); setError(''); setNotice('');
        try { await onResult(await invoke(params)); }
        catch (reason) { setError(reason.message); }
        finally { setBusy(false); }
      }

      async function applyJob(result) {
        refreshVersion.current += 1;
        trackedJobs.current = { ...trackedJobs.current, [result.kind]: result.id };
        setOverview(previous => ({
          ...previous,
          current: { ...previous.current, [result.kind]: result },
          running: previous.running || active.has(result.status),
        }));
        setHistoryJob(previous => previous?.id === result.id ? result : previous);
        await refresh();
      }

      async function filesChanged(removedBatches) {
        const historyRemoved = historyJob && removedBatches.some(batch => batch.kind === historyJob.kind && batch.id === historyJob.id);
        if (historyRemoved) setHistoryJob(previous => previous?.id === historyJob.id ? null : previous);
        await refresh();
        if (historyJob && !historyRemoved) {
          const next = await invoke({ action: 'get', kind: historyJob.kind, id: historyJob.id });
          setHistoryJob(previous => previous?.id === next.id ? next : previous);
        }
      }

      function download(entry, artifact) {
        action({ action: 'download', kind: entry.kind, id: entry.id, artifact },
          result => setNotice(`已保存到「下载」文件夹：${result.name}`));
      }

      function submit(event) {
        event.preventDefault();
        if (page === 'lookup') {
          if (busy || running || !selectedSource || !terms.trim()) return;
          action({ action: 'lookup', sourceId, terms, scope }, async result => {
            pendingFocus.current = 'current';
            await applyJob(result);
          });
          return;
        }
        if (busy || running || !project.trim() || !files.length) return;
        action({ action: 'start', kind: page, project, ...(page === 'drawings' ? { drawingMode } : {}), files: files.map(file => file.path) }, async result => {
          pendingFocus.current = 'current';
          updateDraft(result.kind, emptyDraft);
          await applyJob(result);
        });
      }
      function prepareLookup(entry) {
        const values = entry.kind === 'lookup'
          ? { sourceId: entry.sourceId, targets: entry.terms.filter(word => lookupTargets.includes(word)),
            extra: entry.terms.filter(word => !lookupTargets.includes(word)).join('、'), scope: entry.scope.join('、') }
          : { sourceId: entry.id };
        updateDraft('lookup', values);
        navigate('lookup');
      }
      function pick(entry) {
        action({ action: 'get', kind: entry.kind, id: entry.id }, result => {
          if (page === 'history' && result.id === historyJob?.id) resultRef.current?.focus();
          else pendingFocus.current = 'results';
          setHistoryJob(result); navigate('history');
        });
      }
      const canExport = job?.status === 'preview' && (job.unknown ?? []).every(row => systems[row.id]);
      const results = job && h('section', { className: 'fc-card fc-result', ref: resultRef, tabIndex: -1, 'aria-label': '批次结果' }, h('div', { className: 'fc-body' },
        operation ? h('h2', null, '处理详情') : h('div', { className: 'fc-result-head' },
          h('div', null, h('h2', null, job.project), h('p', { className: 'fc-subtle' }, operations[job.kind].label)),
          h('span', { className: 'fc-state', 'data-state': job.status, role: 'status' }, statuses[job.status])),
        job.kind === 'drawings' ? h('p', { className: 'fc-subtle', role: 'status' },
          job.drawingMode === 'fast' ? `极速模式 · ${fastSummary(job.progress ?? job.fastStats)}` : '标准模式') : null,
        job.message ? h('p', { className: 'fc-error' }, job.message) : null,
        job.kind === 'drawings' && !active.has(job.status) && (job.vision?.unavailable || job.vision?.failedPages > 0)
          ? h('p', { className: 'fc-warn', role: 'status' }, job.vision.unavailable
            ? `本次处理中 DeepSeek Flash 视觉补读不可用或中途中断${job.vision.reason ? `（${job.vision.reason}）` : ''}，部分图纸已按本地 OCR 或文件名兜底，请重点核对整理清单。`
            : `本次处理中有 ${job.vision.failedPages} 张图纸的 DeepSeek Flash 视觉补读失败${job.vision.failureReason ? `（${job.vision.failureReason}）` : ''}，已按本地 OCR 或文件名兜底，请重点核对整理清单。`)
          : null,
        job.counts ? h('div', { className: 'fc-counts' }, Object.entries(job.counts).map(([key, value]) => {
          const label = { source: '源文件', organized: '已整理', excluded: '剔除', failed: '处理失败', rows: '设备条目', quantity: '缺数量', date: '缺出厂日期', proof: '缺证明编号', certificate: '缺合格证',
            sheets: '查阅图纸', pages: '读取页数', hits: '定位部位', plans: '标框图纸', estimated: '估算范围', unchecked: '需人工查阅' }[key];
          return h('span', { key }, `${label} ${value}`);
        })) : null,
        lookupEnabled && job.kind === 'drawings' && ['completed', 'partial'].includes(job.status) && job.artifacts?.some(path => path.endsWith('.zip'))
          ? h('div', null, button('查找设备与部位', () => prepareLookup(job), { disabled: busy })) : null,
        job.kind === 'lookup' ? h(React.Fragment, null,
          h('p', { className: 'fc-subtle' }, `查找「${job.terms.join('、')}」 · ${job.scope.join('、') || '全部已整理图纸'}`),
          job.sourcePartial ? h('p', { className: 'fc-warn' }, '来源批次仅部分完成，本次仅查阅已整理的图纸。') : null,
          job.progress ? h('p', { role: 'status' }, `模型识图 ${job.progress.index} / ${job.progress.total} · ${job.progress.title}`,
            job.progress.tiles ? ` · 第 ${job.progress.page} 页 · ${job.progress.done} / ${job.progress.tiles} 个图块` : '') : null,
          job.counts?.estimated ? h('p', { className: 'fc-warn' }, '部分墙线不完整，已按标注估算范围，请对照原图确认。') : null,
          job.matches?.length ? h('details', null,
            h('summary', null, `查看来源图纸（前 ${job.matches.length} 处）`),
            table(['查找对象', '现场位置', '方位依据', '单体', '图号', '图名', '识别文字', '页码', '图纸'], job.matches.map((row, index) => [
              row.term, row.estimated ? row.location + '（范围估算）' : row.location, row.direction || row.hint, row.building, [row.code, ...(row.related ?? [])].filter(Boolean).join('、'), row.title, row.evidence, row.page,
              button('查看 PDF', () => action({ action: 'source', kind: 'lookup', id: job.id, index }, () => {}), { disabled: busy }),
            ]))) : job.counts ? h('p', { className: 'fc-subtle' }, '没有可输出的标框图纸，请核对原图和查找条件。') : null,
          job.issues?.length ? h('details', null,
            h('summary', { className: 'fc-warn' }, `需人工查阅的图纸（${job.issues.length}）`),
            table(['单体', '图号', '图纸', '页码', '原因'], job.issues.map(row =>
              [row.building, row.code, row.title || row.member, row.page ?? '', row.issue])))
            : job.counts?.unchecked ? h('p', { className: 'fc-warn' }, '有图纸未能完整读取，请核对原图。') : null) : null,
        job.status === 'preview' && job.unknown?.length ? h('div', { className: 'fc-review' }, h('h3', null, '确认消防系统'),
          job.unknown.map(row => h('label', { key: row.id }, h('span', null, row.name, h('small', { className: 'fc-subtle' }, row.model ? ` · ${row.model}` : ''),
            h('br'), h('small', { className: 'fc-subtle' }, [row.source, row.system_hint].filter(Boolean).join(' · '))),
            h('select', { value: systems[row.id] ?? '', onChange: event => setSystem(job.id, row.id, event.target.value) },
              h('option', { value: '' }, '请选择'), job.options.map(option => h('option', { key: option }, option)))))) : null,
        job.rows?.length ? h('div', null, h('p', { className: 'fc-subtle' }, `预览前 ${job.rows.length} 条设备`),
          table(equipmentFields, job.rows.map((row, index) => [systems[index + 1] || row[0], ...row.slice(1, 7)]))) : null,
        job.reviewRows?.length ? h('div', null, h('p', { className: 'fc-subtle' }, '整理清单摘要'),
          table([...drawingFields, '原图'], job.reviewRows.map((row, index) => [
            ...drawingFields.map(key => {
              if (key === '整理图名') return row[key] || row['图签图名'] || row['原始文件名'];
              if (key === '整理图号') return row[key] || row['图签图号'];
              if (key === '说明') return row['说明'] ?? row['剔除关键词或待复核原因'];
              return row[key];
            }),
            row['原始文件名']?.toLowerCase().endsWith('.pdf') && row['状态'] !== '解压失败'
              ? button('查看 PDF', () => action({ action: 'source', id: job.id, index }, () => {}), { disabled: busy, title: row['原始路径'] })
              : row['原始文件名'],
          ]))) : null,
        job.notes?.length ? h('details', null, h('summary', null, '核对提示'), h('ul', null, job.notes.map((note, index) => h('li', { key: index }, note)))) : null,
        h('div', { className: 'fc-outputs fc-actions' },
          job.status === 'preview' ? button('生成原版 .xls', () => action({ action: 'export', id: job.id, systems }, applyJob), { primary: true, disabled: busy || running || !canExport }) : null,
          job.drawingMode === 'fast' && ['paused', 'failed'].includes(job.status) && !job.artifacts?.length
            ? ['fast', 'standard'].map(mode => button(mode === 'fast' ? '继续极速整理' : '改用标准模式',
              () => action({ action: 'retry-drawings', id: job.id, drawingMode: mode }, applyJob),
              { key: mode, primary: mode === 'fast', disabled: busy || running })) : null,
          job.kind === 'drawings' && job.status === 'review' ? button('重新整理', () => action({ action: 'retry-drawings', id: job.id }, applyJob), { disabled: busy || running }) : null,
          job.kind === 'lookup' && !active.has(job.status) ? button('沿用查找条件', () => prepareLookup(job), { disabled: busy }) : null,
          job.kind !== 'lookup' && ['failed', 'partial'].includes(job.status) ? button('带入原件重试', () => action({ action: 'sources', id: job.id, kind: job.kind }, sources => {
            if (drafts[job.kind]?.files.length) throw Error('此页面有尚未提交的文件。请先处理这些文件，再带入本批原件。');
            updateDraft(job.kind, { project: job.project, files: sources }); navigate(job.kind);
          }), { disabled: busy }) : null,
          ...(!operation ? downloadButtons(job, busy, download) : []),
          ...(!active.has(job.status) ? job.artifacts ?? [] : []).map(artifact => button(artifact.split('/').at(-1), () => action({ action: 'reveal', kind: job.kind, id: job.id, artifact }, () => {}), { key: artifact, title: '在文件管理器中显示', disabled: busy })),
          button('打开批次文件夹', () => action({ action: 'reveal', kind: job.kind, id: job.id }, () => {}), { disabled: busy }))));

      const form = page === 'lookup' && lookupEnabled ? h('section', { className: 'fc-card', 'aria-label': '从已整理图纸查找' },
        h('form', { className: 'fc-body', onSubmit: submit },
          h('label', { className: 'fc-input' }, '已整理的图纸批次',
            h('select', { value: selectedSource?.id || '', disabled: busy, onChange: event => updateDraft(page, { sourceId: event.target.value }) },
              h('option', { value: '' }, drawingBatches.length ? '选择项目和整理时间' : '暂无已整理的图纸'),
              drawingBatches.map(entry => h('option', { key: entry.id, value: entry.id },
                `${entry.project} · ${dateTime.format(new Date(entry.createdAt))} · ${statuses[entry.status]}`)))),
          !drawingBatches.length ? h('div', null, button('去整理图纸', () => navigate('drawings'))) : null,
          selectedSource?.status === 'partial' ? h('p', { className: 'fc-warn' }, '这批图纸仅部分完成，本次只查找已整理的文件。') : null,
          h('div', { className: 'fc-input' }, '查找对象',
            h('div', { className: 'fc-targets', role: 'group', 'aria-label': '查找对象' }, lookupTargets.map(name =>
              h('label', { key: name }, h('input', { type: 'checkbox', disabled: busy, checked: targets.includes(name),
                onChange: event => updateDraft(page, { targets: event.target.checked ? [...targets, name] : targets.filter(t => t !== name) }) }), name)))),
          h('label', { className: 'fc-input' }, '补充查找词（选填）',
            h('input', { type: 'text', value: extra, maxLength: 940, disabled: busy,
              placeholder: '可补充项目特有的设备名称或编号', onChange: event => updateDraft(page, { extra: event.target.value }) })),
          h('label', { className: 'fc-input' }, '图纸范围（选填）',
            h('input', { type: 'text', value: scope, maxLength: 1000, disabled: busy,
              placeholder: '填写单体、专业、图名或图号，留空自动选图', onChange: event => updateDraft(page, { scope: event.target.value }) })),
          h('p', { className: 'fc-subtle' }, '气体灭火查消防或消火栓平面图，发电机房等设备房查建筑平面图。每个标框留在对应原图上，PDF 副本打包下载。'),
          h('p', { className: 'fc-subtle' }, '查找会分块发送相关图面和查找词给 DeepSeek Flash，使用模型 OCR 并消耗 Token。请确认项目允许发送。模型不可用时会提示重试。'),
          h('div', { className: 'fc-actions' }, running ? h('p', { className: 'fc-subtle' }, '有批次正在处理') : null,
            button(operation.action, undefined, { type: 'submit', primary: true, disabled: busy || running || !selectedSource || !terms.trim() }))))
        : operation && h('section', { className: 'fc-card', 'aria-label': '新建批次' },
        h('form', { className: 'fc-body', onSubmit: submit },
          h('div', { className: 'fc-drop', 'data-active': drag,
            onDragOver: event => { event.preventDefault(); if (!busy) setDrag(true); },
            onDragLeave: () => setDrag(false),
            onDrop: event => { event.preventDefault(); setDrag(false); addFiles(event.dataTransfer.files); },
          }, icon('upload', 24), h('h3', null, '拖放本机文件'), h('p', { className: 'fc-subtle' }, operation.formats),
          button('选取文件', () => fileInput.current?.click(), { disabled: busy }),
          h('input', { type: 'file', hidden: true, multiple: true, disabled: busy, accept: operation.accept, ref: fileInput,
            onChange: event => { addFiles(event.target.files); event.target.value = ''; } })),
          files.length ? h('ul', { className: 'fc-files' }, files.map(file => h('li', { key: file.path },
            h('span', { title: file.name }, `${file.name} · ${readableSize(file.bytes)}`),
            h('button', { type: 'button', disabled: busy, 'aria-label': `移除 ${file.name}`, onClick: () => updateDraft(page, { files: files.filter(item => item.path !== file.path) }) }, '×')))) : null,
          page === 'drawings' ? h('div', { className: 'fc-input' }, '处理模式',
            h('div', { className: 'fc-targets', role: 'radiogroup', 'aria-label': '处理模式' },
              ...[['standard', '标准模式'], ['fast', '极速模式']].map(([mode, label]) =>
                h('label', { key: mode }, h('input', {
                  type: 'radio', name: 'drawingMode', value: mode, checked: drawingMode === mode, disabled: busy,
                  onChange: () => { setDrawingMode(mode); localStorage.setItem(modeKey, mode); },
                }), label))),
            h('p', { className: 'fc-subtle', role: 'status' }, drawingMode === 'fast'
              ? '适合低配置电脑。联网并行识别，会向 DeepSeek 发送更多图纸局部截图，消耗更多 Token。疑难页会在本机复核。'
              : '优先使用本机 OCR，仅在需要补读时向 DeepSeek 发送局部截图。')) : null,
          h('label', { className: 'fc-input' }, '项目名称', h('input', { type: 'text', value: project, maxLength: 100, disabled: busy, placeholder: '输入项目名称', onChange: event => updateDraft(page, { project: event.target.value }) })),
          h('div', { className: 'fc-actions' }, running ? h('p', { className: 'fc-subtle' }, '有批次正在处理') : null,
            button(operation.action, undefined, { type: 'submit', primary: true, disabled: busy || running || !project.trim() || !files.length }))));

      return h('div', { className: 'fc' },
        h('aside', { className: 'fc-aside' }, h('div', { className: 'fc-chrome', 'data-window-drag': true, 'aria-hidden': true }),
          h('div', { className: 'fc-brand' }, h('span', { className: 'fc-mark' }, icon('brand', 23)), h('strong', null, '小X')),
          h('nav', { className: 'fc-nav', 'aria-label': '小X 导航' },
            Object.entries(navigation).filter(([key]) => key !== 'lookup' || lookupEnabled).map(([key, label]) => h('button', {
            key, type: 'button', 'aria-current': page === key ? 'page' : undefined, disabled: deletingFiles, onClick: () => navigate(key),
          }, icon(key, 18), label))),
          h(WorkbenchUpdate, { invoke, isOpen, home: page === 'home', disabled: busy || running || deletingFiles || workspaceMissing })),
        h('div', { className: 'fc-main' }, h('div', { className: 'fc-topbar', 'data-window-drag': true },
          h('label', { className: 'fc-theme', title: '切换界面配色' },
            icon('palette', 16), h('select', { 'aria-label': '切换界面配色', value: theme, onChange: event => changeTheme(event.target.value) },
              Object.entries(palettes).map(([key, palette]) => h('option', { key, value: key }, palette.label)))),
          button(h(React.Fragment, null, '原生 DSH', icon('native', 16)), toNative)),
          h('main', { className: 'fc-scroll', ref: scroller }, h('div', { className: 'fc-content' },
            h('header', { className: page === 'home' ? 'fc-welcome' : 'fc-heading' }, h('div', { className: 'fc-title' },
              h('h1', { id: 'fc-page-title', ref: heading, tabIndex: -1 }, page === 'home' ? '小X' : operation?.label ?? navigation[page]),
              page === 'home' ? h('p', null, '消防工作台') : null,
              operation ? h('p', { className: 'fc-subtle' }, `${operation.description} 输出 ${operation.output}。`) : null),
              page === 'home' ? h(HomeClock, { isOpen }) : null),
            error ? h('p', { className: 'fc-error', role: 'alert' }, error) : null,
            workspaceMissing ? h('section', { className: 'fc-card fc-current', 'aria-label': '定位小X工作区' },
              h('h2', null, '未找到小X工作区目录'),
              h('p', { className: 'fc-subtle' }, '请输入小X安装目录的路径，或选取该目录内的文件（如 README.md）。'),
              h('label', { className: 'fc-input' }, '工作区路径',
                h('input', { type: 'text', value: workspaceDraft, disabled: busy, placeholder: '/path/to/xiaox-workbench',
                  onChange: event => setWorkspaceDraft(event.target.value) })),
              h('input', { type: 'file', hidden: true, disabled: busy, ref: workspaceFileInput,
                onChange: event => { pickWorkspaceFile(event.target.files); event.target.value = ''; } }),
              h('div', { className: 'fc-actions' },
                window.__DSH_HOST_PATHS__?.pathFor ? button('选取目录内文件', () => workspaceFileInput.current?.click(), { disabled: busy }) : null,
                button('连接工作区', () => applyWorkspacePath(workspaceDraft), { primary: true, disabled: busy || !workspaceDraft.trim() }))) : null,
            notice ? h('p', { className: 'fc-notice', role: 'status' }, notice) : null,
            page === 'home' ? h(Home, { navigate, history, pick, busy, lookupEnabled }) : null,
            page === 'history' ? h(React.Fragment, null,
              h('div', { className: 'fc-section-head' }, h('p', { className: 'fc-subtle' }, history.length === 40 ? '显示最近 40 批。' : '选择批次查看进度和成品。'),
                button('刷新', () => refresh().catch(reason => setError(reason.message)), { disabled: busy })),
              h(BatchList, { items: history, selected: job?.id, pick, busy }), results) : null,
            page === 'wechat' ? h(Wechat, { invoke, isOpen }) : null,
            page === 'files' ? h(FileManagement, { invoke, onChanged: filesChanged, lockNavigation: setDeletingFiles, running }) : null,
            operation ? h(CurrentProject, { job, kind: page, busy, download, showDetails: () => resultRef.current?.focus(), focusRef: currentRef }) : null,
            form,
            operation ? results : null))));
    }

    function createModeStore() {
      let open = true;
      const subscribers = new Set();
      return {
        snapshot: () => open,
        subscribe(callback) { subscribers.add(callback); return () => subscribers.delete(callback); },
        set(next) {
          if (next === open) return;
          open = next;
          subscribers.forEach(callback => callback());
        },
      };
    }

    function WorkspaceWindow({ mode, invoke }) {
      const dialog = useRef(null);
      const isOpen = useSyncExternalStore(mode.subscribe, mode.snapshot);
      const [theme, setTheme] = useState(() => {
        const saved = localStorage.getItem(themeKey) || localStorage.getItem(`${themeKey}:${workspace}`);
        return Object.hasOwn(palettes, saved) ? saved : 'cobalt';
      });
      function changeTheme(next) {
        setTheme(next);
        localStorage.setItem(themeKey, next);
      }
      const toNative = () => mode.set(false);
      useLayoutEffect(() => {
        const node = dialog.current;
        if (isOpen && !node.open) node.showModal();
        if (!isOpen && node.open) node.close();
      }, [isOpen]);
      return h('dialog', {
        className: 'fc-shell', ref: dialog, 'aria-labelledby': 'fc-page-title', style: palettes[theme].colors,
        onCancel: event => { event.preventDefault(); toNative(); },
        onClose: event => { if (!event.currentTarget.open) toNative(); },
      }, h('style', null, css), h(Workbench, { invoke, isOpen, toNative, theme, changeTheme }));
    }

    return {
      inject: ['slots', 'layout', 'remote', 'remote.commands', 'remote.session', 'remote.workspace', 'locale'],
      apply(ctx) {
        const invoke = makeClient(ctx);
        const mode = createModeStore();
        const panelInfo = ctx.layout.panelInfo;
        const initialPanel = panelInfo.getSnapshot().activePanelId;
        let previousPanel = initialPanel === panelId ? null : initialPanel;
        ctx.effect(() => panelInfo.subscribe(() => {
          const selected = panelInfo.getSnapshot().activePanelId;
          if (selected !== panelId) previousPanel = selected;
        }), 'remember last native panel');
        ctx.effect(() => ctx.locale.register('firecheck', { zh: { panel: '小X' }, en: { panel: '小X' } }), '小X language');
        const t = ctx.locale.bind('firecheck');
        function NativeLauncher() {
          useEffect(() => {
            mode.set(true);
            try { ctx.layout.selectPanel(previousPanel); }
            catch { ctx.layout.selectPanel(null); }
          }, []);
          return null;
        }
        ctx.slots.inject('shell.overlay', () => ctx.slots.register({
          name: 'shell.overlay', id: panelId,
        }, () => h(WorkspaceWindow, { mode, invoke })));
        ctx.slots.inject('main', () => ctx.slots.register({ name: 'main', key: panelId }, NativeLauncher));
        ctx.slots.inject('sidebar.panellist', () => ctx.slots.register({
          name: 'sidebar.panellist', id: panelId, order: 7, label: () => t('panel'), locale: 'firecheck',
        }, ({ size }) => icon('brand', size)));
      },
    };
  },
});
