(() => {
  const header = document.querySelector(".topbar");
  if (!header) return;

  const items = [
    ["search.html", "문서 조회", "all", '<path d="M5 4h14v16H5zM8 8h8m-8 4h8m-8 4h5"/>'],
    ["document_management.html", "문서 관리", "management", '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/>'],
    ["spl_upload.html", "문서 업로드", "upload", '<path d="M12 16V4m0 0L7 9m5-5 5 5M5 16v4h14v-4"/>'],
    ["incident_guide.html", "로그분석", "all", '<path d="M12 3 3 19h18L12 3ZM12 9v4m0 3h.01"/>'],
    ["admin.html", "데이터 관리", "admin", '<ellipse cx="12" cy="5" rx="7" ry="3"/><path d="M5 5v12c0 1.7 3 3 7 3s7-1.3 7-3V5M5 11c0 1.7 3 3 7 3s7-1.3 7-3"/>'],
  ];
  const page = window.location.pathname.split("/").pop() || "spl_upload.html";
  const sidebar = document.createElement("aside");
  sidebar.id = "workspace-sidebar";
  sidebar.className = "workspace-sidebar";
  sidebar.innerHTML = '<button class="workspace-sidebar__dismiss" type="button" aria-label="메뉴 닫기">×</button>' +
    '<nav class="workspace-sidebar__links" aria-label="주요 메뉴"></nav>';
  const navigation = sidebar.querySelector("nav");
  const dismiss = sidebar.querySelector("button");
  for (const [href, label, access, icon] of items) {
    const link = document.createElement("a");
    link.className = "workspace-sidebar__link";
    link.href = href;
    link.dataset.workspaceAccess = access;
    link.hidden = access !== "all";
    if (href === page) link.setAttribute("aria-current", "page");
    link.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icon}</svg><span>${label}</span>`;
    navigation.append(link);
  }

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "workspace-sidebar__toggle";
  toggle.setAttribute("aria-label", "메뉴 열기");
  toggle.setAttribute("aria-controls", sidebar.id);
  toggle.setAttribute("aria-expanded", "false");
  toggle.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg>';
  (header.querySelector(".brand") || header.firstElementChild).prepend(toggle);
  const shade = document.createElement("div");
  shade.className = "workspace-sidebar__shade";
  shade.setAttribute("aria-hidden", "true");
  document.body.prepend(sidebar, shade);
  document.body.classList.add("workspace-shell");
  const syncSidebarPosition = () => {
    const height = header.getBoundingClientRect().height;
    document.body.style.setProperty("--workspace-sidebar-top", `${height}px`);
  };
  syncSidebarPosition();
  new ResizeObserver(syncSidebarPosition).observe(header);
  const history = document.querySelector("#chat-history");
  if (history) sidebar.append(history);

  const compact = window.matchMedia("(max-width: 900px)");
  function setMenu(open, restoreFocus = true) {
    document.body.toggleAttribute("data-workspace-menu-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    header.inert = open;
    const main = document.querySelector("main");
    if (main) main.inert = open;
    if (open) dismiss.focus();
    else if (restoreFocus) toggle.focus();
  }
  toggle.addEventListener("click", () => setMenu(true));
  dismiss.addEventListener("click", () => setMenu(false));
  shade.addEventListener("click", () => setMenu(false));
  navigation.addEventListener("click", (event) => {
    if (compact.matches && event.target.closest("a")) setMenu(false, false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && document.body.hasAttribute("data-workspace-menu-open")) setMenu(false);
  });
  compact.addEventListener("change", (event) => {
    if (!event.matches) setMenu(false, false);
  });

  function setUser(user) {
    const roles = Array.isArray(user.roles) ? user.roles.map((role) => String(role).toLowerCase()) : [];
    const admin = roles.some((role) => ["admin", "thanos"].includes(role));
    const upload = admin || roles.some((role) => ["uploader", "operator"].includes(role));
    const access = { all: true, admin, upload, management: upload && !user.temporary_access };
    for (const link of navigation.children) link.hidden = !access[link.dataset.workspaceAccess];
    const account = header.querySelector("[data-workspace-account]");
    if (!account || user.temporary_access || !user.employee_name) return;

    const name = user.employee_id ? `${user.employee_name} (${user.employee_id})` : user.employee_name;
    const identity = [name, user.department, user.upper_department].filter(Boolean).join(" / ");
    const nameElement = account.querySelector("[data-account-name]");
    nameElement.textContent = identity;
    nameElement.title = identity;
    account.querySelector("[data-account-avatar]").textContent = Array.from(user.employee_name)[0];
    const role = admin ? "admin" : upload ? "uploader" : "viewer";
    const roleLabels = { admin: "관리자 권한 · 모든 화면 접근", uploader: "업로더 권한 · 등록 및 조회", viewer: "뷰어 권한 · 조회 전용" };
    const roleElement = account.querySelector("[data-account-role]");
    roleElement.title = roleLabels[role];
    roleElement.setAttribute("aria-label", roleLabels[role]);
    for (const image of roleElement.querySelectorAll("[data-role-icon]")) image.hidden = image.dataset.roleIcon !== role;
    account.hidden = false;
  }
  window.workspaceNavigation = { setUser, closeMenu: () => setMenu(false, false) };
  header.querySelector("[data-workspace-logout]")?.addEventListener("click", async () => {
    await fetch("/api/v1/auth/logout", { method: "POST", credentials: "same-origin" });
    window.location.replace("/login");
  });
  if (document.body.hasAttribute("data-workspace-fetch-user")) {
    fetch("/api/v1/auth/me", { credentials: "same-origin" }).then(async (response) => {
      if (!response.ok) return;
      const user = await response.json();
      setUser(user);
      const identity = header.querySelector("[data-workspace-user]");
      if (identity && !user.temporary_access && user.employee_name) {
        identity.textContent = user.employee_name;
        identity.hidden = false;
      }
    }).catch(console.warn);
  }
})();
