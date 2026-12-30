import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentType,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  Link,
} from "react-router-dom";
import {
  Activity,
  ArrowRight,
  Camera,
  Check,
  CornerDownLeft,
  Copy,
  Cpu,
  FileClock,
  FileUp,
  Gauge,
  Grid2X2,
  Headphones,
  Laptop,
  LogOut,
  Menu,
  Monitor,
  Moon,
  Network,
  Package,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  ShieldCheck,
  Settings,
  Sun,
  Usb,
  UserRoundCheck,
  X,
} from "lucide-react";
import { LoginPage, useAuth } from "../features/auth/AuthProvider";
import { DashboardPage } from "../features/dashboard/DashboardPage";
import { DevicesPage } from "../features/devices/DevicesPage";
import { DeviceDetailPage } from "../features/devices/DeviceDetailPage";
import { RoomsPage } from "../features/rooms/RoomsPage";
import { EnrollmentPage } from "../features/enrollment/EnrollmentPage";
import { enrollmentApi } from "../features/enrollment/api";
import { SettingsPage } from "../features/settings/SettingsPage";
import { AuditPage } from "../features/audit/AuditPage";
import { SoftwarePage } from "../features/software/SoftwarePage";
import { SoftwareDeploymentPage } from "../features/software/SoftwareDeploymentPage";
import { ProcessMonitoringPage } from "../features/devices/ProcessMonitoringPage";
import { NetworkMonitoringPage } from "../features/network/NetworkMonitoringPage";
import { FleetRemoteAccessPage, UsbMonitoringPage } from "../features/devices/FleetMonitoringPages";
import { ScreenshotMonitoringPage } from "../features/devices/ScreenshotMonitoringPage";
import { ExamsPage } from "../features/exams/ExamsPage";
import { CamerasPage } from "../features/cameras/CamerasPage";
import { FilesPage } from "../features/files/FilesPage";
import { GuiPreviewPage } from "../features/gui-preview/GuiPreviewPage";
import type { Device } from "../lib/types";

type Nav = {
  label: string;
  path: string;
  icon: ComponentType<{ size?: number }>;
  subtitle: string;
};
const groups: { title: string; items: Nav[] }[] = [
  {
    title: "WORKSPACE",
    items: [
      { label: "Overview", path: "/", icon: Gauge, subtitle: "Your labs at a glance" },
      { label: "Rooms & Labs", path: "/rooms", icon: Grid2X2, subtitle: "Floor plans and seats" },
      { label: "Exams", path: "/exams", icon: ShieldCheck, subtitle: "Exam sessions and reports" },
      { label: "Devices", path: "/devices", icon: Laptop, subtitle: "Every computer, one list" },
      {
        label: "Enrollment Requests",
        path: "/enrollment",
        icon: UserRoundCheck,
        subtitle: "New computers waiting for approval",
      },
    ],
  },
  {
    title: "MONITORING",
    items: [
      { label: "Software Inventory", path: "/software", icon: Package, subtitle: "What is installed where" },
      { label: "Software Deployment", path: "/deployment", icon: Cpu, subtitle: "Install and update software" },
      { label: "Process Monitoring", path: "/processes", icon: Activity, subtitle: "Running programs across labs" },
      { label: "Network Monitoring", path: "/network", icon: Network, subtitle: "Connections and traffic" },
      { label: "USB Monitoring", path: "/usb", icon: Usb, subtitle: "USB device activity" },
      { label: "Remote Desktop", path: "/remote-access", icon: Headphones, subtitle: "Control a computer remotely" },
      { label: "Screenshots", path: "/screenshots", icon: Camera, subtitle: "Live screen previews" },
      { label: "File uploads", path: "/files", icon: FileUp, subtitle: "Files sent from devices" },
    ],
  },
  {
    title: "SYSTEM",
    items: [
      { label: "Audit Logs", path: "/audit", icon: FileClock, subtitle: "Who did what, and when" },
      { label: "GUI Interactions", path: "/gui-preview", icon: Monitor, subtitle: "Interface activity preview" },
      { label: "Settings", path: "/settings", icon: Settings, subtitle: "Console preferences" },
    ],
  },
];

const bottomNav: Nav[] = [
  { label: "Overview", path: "/", icon: Gauge, subtitle: "" },
  { label: "Rooms", path: "/rooms", icon: Grid2X2, subtitle: "" },
  { label: "Devices", path: "/devices", icon: Laptop, subtitle: "" },
  { label: "Enrollment", path: "/enrollment", icon: UserRoundCheck, subtitle: "" },
];

const WINDOWS_SERVICE_DIAGNOSTIC_COMMAND = String.raw`sc.exe queryex LabGuardAgent; sc.exe qc LabGuardAgent; @(Get-WinEvent -FilterHashtable @{LogName='System';StartTime=(Get-Date).AddMinutes(-30)} -ErrorAction SilentlyContinue; Get-WinEvent -FilterHashtable @{LogName='Application';StartTime=(Get-Date).AddMinutes(-30)} -ErrorAction SilentlyContinue) | Where-Object { $_.Message -match 'LabGuardAgent|pythonservice' -or $_.ProviderName -match 'Python|Application Error|Windows Error Reporting' } | Select-Object -First 20 TimeCreated,ProviderName,Id,LevelDisplayName,Message | Format-List; if (Test-Path "$env:ProgramData\LabGuard\labguard-agent.log") { Get-Content "$env:ProgramData\LabGuard\labguard-agent.log" -Tail 80 } else { Write-Output 'No LabGuard agent log was created.' }`;
const PYWIN32_SERVICE_DEBUG_COMMAND = String.raw`& "C:\Program Files\Python312\pythonservice.exe" -debug LabGuardAgent; Write-Output "pythonservice exit code: $LASTEXITCODE"`;

function roleLabel(role: string | undefined) {
  if (!role) return "";
  return role
    .toLowerCase()
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function PendingBadge({ count, className = "" }: { count: number; className?: string }) {
  if (count <= 0) return null;
  return (
    <span
      className={`grid h-5 min-w-5 shrink-0 place-items-center rounded-full bg-amber-400 px-1 text-[11px] font-bold leading-none text-amber-950 ${className}`}
      aria-label={`${count} waiting for approval`}
    >
      {count > 99 ? "99+" : count}
    </span>
  );
}

function Protected({ children }: { children: React.ReactNode }) {
  const { admin, ready } = useAuth();
  if (!ready) return null;
  return admin ? <>{children}</> : <Navigate to="/login" replace />;
}

type PaletteItem =
  | { kind: "page"; nav: Nav }
  | { kind: "device"; query: string };

function Shell({ children }: { children: ReactNode }) {
  const { admin, logout } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem("labguard-sidebar") === "collapsed",
  );
  const [theme, setTheme] = useState<"light" | "dark">(() => {
    const stored = localStorage.getItem("labguard-theme");
    return stored === "dark" || stored === "light"
      ? stored
      : document.documentElement.dataset.theme === "dark"
        ? "dark"
        : "light";
  });
  const [deviceSearch, setDeviceSearch] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [highlight, setHighlight] = useState(0);
  const [diagnosticCopyStatus, setDiagnosticCopyStatus] = useState<"idle" | "copied" | "failed">("idle");
  const [serviceDebugCopyStatus, setServiceDebugCopyStatus] = useState<"idle" | "copied" | "failed">("idle");
  const searchRef = useRef<HTMLInputElement>(null);

  // Same query key as Dashboard/Enrollment, so the badge shares their cache.
  const pending = useQuery({
    queryKey: ["enrollment"],
    queryFn: enrollmentApi.pending,
  });
  const pendingCount = pending.data?.length ?? 0;

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    document.documentElement.classList.toggle("dark", theme === "dark");
    localStorage.setItem("labguard-theme", theme);
  }, [theme]);

  useEffect(() => {
    localStorage.setItem(
      "labguard-sidebar",
      collapsed ? "collapsed" : "expanded",
    );
  }, [collapsed]);

  useEffect(() => {
    window.scrollTo({ top: 0 });
    setOpen(false);
    setSearchOpen(false);
    setPaletteOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!open) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [open]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setSearchOpen(true);
        setPaletteOpen(true);
        window.setTimeout(() => searchRef.current?.focus(), 0);
      } else if (event.key === "Escape") {
        setOpen(false);
        setPaletteOpen(false);
        setSearchOpen(false);
        searchRef.current?.blur();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const isActive = (path: string) =>
    path === "/"
      ? location.pathname === "/"
      : location.pathname === path ||
        (path === "/devices" && location.pathname.startsWith("/devices/"));

  const current =
    groups.flatMap((g) => g.items).find((i) => location.pathname === i.path) ??
    (location.pathname.startsWith("/devices/")
      ? { label: "Device details", path: "/devices", icon: Laptop, subtitle: "One computer, in detail" }
      : { label: "Workspace", path: "/", icon: Gauge, subtitle: "Your labs at a glance" });
  const CurrentIcon = current.icon;

  const paletteItems = useMemo<PaletteItem[]>(() => {
    const query = deviceSearch.trim().toLowerCase();
    const pages = groups
      .flatMap((g) => g.items)
      .filter((item) => !query || item.label.toLowerCase().includes(query))
      .slice(0, query ? 6 : 5)
      .map((nav): PaletteItem => ({ kind: "page", nav }));
    return query
      ? [...pages, { kind: "device", query: deviceSearch.trim() }]
      : pages;
  }, [deviceSearch]);

  const choosePalette = (item: PaletteItem) => {
    setPaletteOpen(false);
    setSearchOpen(false);
    if (item.kind === "page") {
      setDeviceSearch("");
      navigate(item.nav.path);
    } else {
      navigate(`/devices?search=${encodeURIComponent(item.query)}`);
    }
  };

  const submitSearch = () => {
    navigate(
      `/devices${deviceSearch.trim() ? `?search=${encodeURIComponent(deviceSearch.trim())}` : ""}`,
    );
  };

  const copyServiceDiagnosticCommand = async () => {
    try {
      await navigator.clipboard.writeText(WINDOWS_SERVICE_DIAGNOSTIC_COMMAND);
      setDiagnosticCopyStatus("copied");
    } catch {
      setDiagnosticCopyStatus("failed");
    }
  };

  const copyServiceDebugCommand = async () => {
    try {
      await navigator.clipboard.writeText(PYWIN32_SERVICE_DEBUG_COMMAND);
      setServiceDebugCopyStatus("copied");
    } catch {
      setServiceDebugCopyStatus("failed");
    }
  };

  return (
    <div className="app-shell min-h-screen bg-[var(--color-bg)]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[60] focus:rounded-lg focus:bg-[var(--color-primary)] focus:px-3 focus:py-2 focus:text-[12px] focus:font-semibold focus:text-white"
      >
        Skip to content
      </a>

      {/* Floating sidebar (drawer on mobile) */}
      <aside
        className={`app-sidebar fixed bottom-3 left-3 top-3 z-30 flex w-[248px] flex-col overflow-hidden rounded-3xl border border-white/10 bg-gradient-to-b from-slate-900 via-slate-950 to-[#0a1128] px-3 py-4 text-white shadow-2xl shadow-slate-950/30 transition-all motion-safe:duration-300 max-[1100px]:w-[232px] ${
          collapsed ? "min-[721px]:w-[76px] min-[721px]:px-2" : ""
        } max-[720px]:bottom-0 max-[720px]:left-0 max-[720px]:top-0 max-[720px]:w-[284px] max-[720px]:rounded-none max-[720px]:rounded-r-3xl ${
          open ? "max-[720px]:translate-x-0" : "max-[720px]:-translate-x-[110%]"
        }`}
        aria-label="Primary"
      >
        <div
          aria-hidden="true"
          className="pointer-events-none absolute -right-16 -top-16 h-44 w-44 rounded-full bg-blue-600/25 blur-3xl"
        />
        <div className={`relative flex min-h-10 items-center gap-2.5 px-2 pb-4 ${collapsed ? "min-[721px]:flex-col min-[721px]:gap-2 min-[721px]:px-0" : ""}`}>
          <span className="grid h-10 w-10 shrink-0 place-items-center rounded-2xl bg-gradient-to-br from-blue-400 via-blue-600 to-indigo-700 text-lg font-extrabold shadow-lg shadow-blue-600/40 ring-1 ring-white/20">
            L
          </span>
          <div className={`min-w-0 ${collapsed ? "min-[721px]:hidden" : ""}`}>
            <strong className="block text-[16px] leading-tight tracking-tight">LabGuard</strong>
            <small className="block text-[10px] font-semibold tracking-[1.6px] text-slate-400">
              ADMIN CONSOLE
            </small>
          </div>
          <button
            className={`ml-auto grid h-9 w-9 place-items-center rounded-xl border-0 bg-white/5 text-slate-400 outline-none transition hover:bg-white/10 hover:text-white focus-visible:ring-2 focus-visible:ring-blue-400 max-[720px]:hidden ${collapsed ? "min-[721px]:ml-0" : ""}`}
            onClick={() => setCollapsed((value) => !value)}
            aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
            aria-pressed={collapsed}
            title={collapsed ? "Expand navigation" : "Collapse navigation"}
          >
            {collapsed ? <PanelLeftOpen size={17} /> : <PanelLeftClose size={17} />}
          </button>
          <button
            className="ml-auto hidden h-11 w-11 place-items-center rounded-xl border-0 bg-white/5 text-slate-300 max-[720px]:grid"
            onClick={() => setOpen(false)}
            aria-label="Close navigation"
          >
            <X size={18} />
          </button>
        </div>

        {pendingCount > 0 && (
          <Link
            to="/enrollment"
            onClick={() => setOpen(false)}
            className={`relative mb-4 flex items-center gap-2.5 rounded-2xl border border-amber-400/30 bg-amber-400/10 p-3 outline-none transition hover:bg-amber-400/15 focus-visible:ring-2 focus-visible:ring-amber-300 ${collapsed ? "min-[721px]:hidden" : ""}`}
          >
            <span className="relative grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-amber-400 text-amber-950">
              <UserRoundCheck size={18} />
            </span>
            <span className="min-w-0 flex-1">
              <strong className="block text-[13px] leading-tight">
                {pendingCount} waiting for approval
              </strong>
              <small className="block text-[11px] text-amber-200/80">
                Review new computers
              </small>
            </span>
            <ArrowRight size={16} className="shrink-0 text-amber-300" />
          </Link>
        )}

        <nav className="relative flex-1 overflow-y-auto pr-0.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden" aria-label="Sections">
          {groups.map((group) => (
            <div className="mb-4" key={group.title}>
              <p className={`mb-1.5 px-2.5 text-[10px] font-bold tracking-[1.4px] text-slate-500 ${collapsed ? "min-[721px]:hidden" : ""}`}>
                {group.title}
              </p>
              {collapsed && (
                <div aria-hidden="true" className="mx-auto mb-2 hidden h-px w-8 bg-white/10 min-[721px]:block" />
              )}
              {group.items.map((item) => {
                const Icon = item.icon;
                const active = isActive(item.path);
                const showBadge = item.path === "/enrollment" && pendingCount > 0;
                return (
                  <Link
                    onClick={() => setOpen(false)}
                    className={`group relative my-0.5 flex h-11 items-center gap-3 rounded-xl px-2 text-[13px] outline-none transition motion-safe:duration-150 focus-visible:ring-2 focus-visible:ring-blue-400 ${
                      collapsed ? "min-[721px]:justify-center min-[721px]:gap-0 min-[721px]:px-0" : ""
                    } ${
                      active
                        ? "bg-gradient-to-r from-blue-600 to-indigo-600 font-semibold text-white shadow-lg shadow-blue-950/50"
                        : "text-slate-400 hover:bg-white/[0.07] hover:text-white"
                    }`}
                    to={item.path}
                    key={item.path}
                    title={showBadge ? `${item.label} (${pendingCount} waiting)` : item.label}
                    aria-current={active ? "page" : undefined}
                  >
                    <span
                      className={`relative grid h-8 w-8 shrink-0 place-items-center rounded-lg transition ${
                        active ? "bg-white/15 text-white" : "bg-white/[0.04] text-slate-400 group-hover:text-slate-200"
                      }`}
                    >
                      <Icon size={17} />
                      {showBadge && collapsed && (
                        <span className="absolute -right-1.5 -top-1.5 hidden min-[721px]:block">
                          <PendingBadge count={pendingCount} className="h-4 min-w-4 text-[10px]" />
                        </span>
                      )}
                    </span>
                    <span className={`min-w-0 flex-1 truncate ${collapsed ? "min-[721px]:hidden" : ""}`}>
                      {item.label}
                    </span>
                    {showBadge && (
                      <span className={collapsed ? "min-[721px]:hidden" : ""}>
                        <PendingBadge count={pendingCount} />
                      </span>
                    )}
                  </Link>
                );
              })}
            </div>
          ))}
        </nav>

        <div className={`relative mt-2 flex items-center gap-2.5 rounded-2xl border border-white/10 bg-white/[0.05] p-2.5 ${collapsed ? "min-[721px]:flex-col min-[721px]:p-2" : ""}`}>
          <span className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-gradient-to-br from-blue-400 to-indigo-600 text-xs font-bold text-white ring-2 ring-white/15">
            {admin?.username?.slice(0, 1).toUpperCase()}
          </span>
          <span className={`min-w-0 flex-1 ${collapsed ? "min-[721px]:hidden" : ""}`}>
            <strong className="block truncate text-[13px] leading-tight">{admin?.username}</strong>
            <small className="block truncate text-[11px] text-slate-400">
              {roleLabel(admin?.role)}
            </small>
          </span>
          <button
            className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border-0 bg-transparent text-slate-400 outline-none transition hover:bg-red-500/15 hover:text-red-300 focus-visible:ring-2 focus-visible:ring-blue-400"
            title="Sign out"
            aria-label="Sign out"
            onClick={() => void logout()}
          >
            <LogOut size={16} />
          </button>
        </div>
      </aside>

      {open && (
        <button
          className="fixed inset-0 z-20 hidden bg-slate-950/50 backdrop-blur-sm max-[720px]:block"
          onClick={() => setOpen(false)}
          aria-label="Close navigation"
        />
      )}

      <main
        id="main-content"
        tabIndex={-1}
        className={`app-main flex min-h-screen flex-col bg-[var(--color-bg)] outline-none transition-all motion-safe:duration-300 ${
          collapsed
            ? "min-[721px]:ml-[100px]"
            : "min-[721px]:ml-[272px] min-[721px]:max-[1100px]:ml-[256px]"
        } max-[720px]:ml-0`}
      >
        {/* Solid sticky topbar */}
        <header className="sticky top-0 z-20 border-b border-[var(--color-border)] bg-[color-mix(in_srgb,var(--color-surface)_92%,transparent)] backdrop-blur-xl">
          <div className="mx-auto flex h-16 w-full max-w-[1440px] items-center justify-between gap-3 px-6 max-[1100px]:px-4 max-[720px]:px-3">
            <div className={`flex min-w-0 items-center gap-3 ${searchOpen ? "max-[720px]:hidden" : ""}`}>
              <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-gradient-to-br from-blue-500 to-indigo-600 text-white shadow-md shadow-blue-600/25">
                <CurrentIcon size={18} />
              </span>
              <span className="min-w-0">
                <strong className="block truncate text-[15px] leading-tight tracking-tight text-[var(--color-foreground)]">
                  {current.label}
                </strong>
                <small className="block truncate text-[12px] text-[var(--color-muted)] max-[900px]:hidden">
                  {current.subtitle}
                </small>
              </span>
            </div>

            <div className={`flex min-w-0 items-center gap-1.5 ${searchOpen ? "max-[720px]:flex-1" : ""}`}>
              <div
                className={`relative ${searchOpen ? "max-[720px]:min-w-0 max-[720px]:flex-1" : ""}`}
                onBlur={(event) => {
                  if (!event.currentTarget.contains(event.relatedTarget as Node)) {
                    setPaletteOpen(false);
                    if (!deviceSearch) setSearchOpen(false);
                  }
                }}
              >
                <form
                  role="search"
                  className={`flex h-10 w-[300px] items-center gap-1.5 rounded-full border border-[var(--color-border)] bg-[var(--color-surface-subtle)] pl-1.5 pr-2 text-[var(--color-muted)] transition-all motion-safe:duration-200 focus-within:border-[var(--color-primary)] focus-within:bg-[var(--color-surface)] focus-within:ring-4 focus-within:ring-[var(--color-primary-soft)] max-[1100px]:w-[220px] ${
                    searchOpen
                      ? "max-[720px]:w-full"
                      : "max-[720px]:w-10 max-[720px]:border-transparent max-[720px]:bg-transparent max-[720px]:px-0"
                  }`}
                  onSubmit={(event) => {
                    event.preventDefault();
                    if (paletteOpen && paletteItems[highlight]) {
                      choosePalette(paletteItems[highlight]);
                    } else {
                      submitSearch();
                    }
                  }}
                >
                  <button
                    type="button"
                    className="grid h-8 w-8 shrink-0 place-items-center rounded-full border-0 bg-transparent text-inherit min-[721px]:pointer-events-none"
                    aria-label="Search"
                    onClick={() => {
                      setSearchOpen(true);
                      setPaletteOpen(true);
                      window.setTimeout(() => searchRef.current?.focus(), 0);
                    }}
                  >
                    <Search size={16} />
                  </button>
                  <input
                    ref={searchRef}
                    role="combobox"
                    aria-expanded={paletteOpen}
                    aria-controls="command-palette"
                    aria-activedescendant={
                      paletteOpen ? `palette-item-${highlight}` : undefined
                    }
                    className={`w-full min-w-0 border-0 bg-transparent text-[13px] text-[var(--color-foreground)] outline-none placeholder:text-[var(--color-muted)] max-[720px]:text-[16px] ${searchOpen ? "" : "max-[720px]:hidden"}`}
                    aria-label="Search pages and devices"
                    placeholder="Search pages or devices…"
                    value={deviceSearch}
                    onFocus={() => {
                      setSearchOpen(true);
                      setPaletteOpen(true);
                    }}
                    onChange={(event) => {
                      setDeviceSearch(event.target.value);
                      setHighlight(0);
                      setPaletteOpen(true);
                    }}
                    onKeyDown={(event) => {
                      if (event.key === "ArrowDown") {
                        event.preventDefault();
                        setPaletteOpen(true);
                        setHighlight((h) => Math.min(h + 1, paletteItems.length - 1));
                      } else if (event.key === "ArrowUp") {
                        event.preventDefault();
                        setHighlight((h) => Math.max(h - 1, 0));
                      }
                    }}
                  />
                  {deviceSearch ? (
                    <button
                      type="button"
                      className="grid h-7 w-7 shrink-0 place-items-center rounded-full border-0 bg-transparent text-inherit hover:text-[var(--color-foreground)]"
                      aria-label="Clear search"
                      onClick={() => {
                        setDeviceSearch("");
                        setHighlight(0);
                        searchRef.current?.focus();
                      }}
                    >
                      <X size={14} />
                    </button>
                  ) : (
                    <kbd className="shrink-0 rounded-md border border-[var(--color-border)] bg-[var(--color-surface)] px-1.5 py-0.5 text-[10px] font-bold text-[var(--color-muted)] max-[720px]:hidden">
                      ⌘K
                    </kbd>
                  )}
                </form>

                {paletteOpen && (
                  <div
                    id="command-palette"
                    role="listbox"
                    aria-label="Search results"
                    className="absolute right-0 top-[calc(100%+8px)] z-40 max-h-[min(420px,calc(100dvh-96px))] w-[min(360px,calc(100vw-24px))] overflow-y-auto rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-1.5 shadow-2xl shadow-slate-950/15"
                  >
                    <p className="px-2.5 pb-1 pt-2 text-[10px] font-bold tracking-[1.2px] text-[var(--color-muted)]">
                      {deviceSearch.trim() ? "RESULTS" : "JUMP TO"}
                    </p>
                    {paletteItems.map((item, index) => {
                      const selected = index === highlight;
                      if (item.kind === "device") {
                        return (
                          <button
                            key="device-search"
                            id={`palette-item-${index}`}
                            role="option"
                            aria-selected={selected}
                            type="button"
                            onMouseEnter={() => setHighlight(index)}
                            onMouseDown={(event) => {
                              event.preventDefault();
                              choosePalette(item);
                            }}
                            onClick={() => choosePalette(item)}
                            className={`flex w-full items-center gap-2.5 rounded-xl border-0 px-2.5 py-2.5 text-left text-[13px] outline-none transition ${
                              selected
                                ? "bg-[var(--color-primary-soft)] text-[var(--color-foreground)]"
                                : "bg-transparent text-[var(--color-muted)]"
                            }`}
                          >
                            <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--color-primary-soft)] text-[var(--color-primary)]">
                              <Search size={15} />
                            </span>
                            <span className="min-w-0 flex-1 truncate">
                              Search devices for{" "}
                              <strong className="text-[var(--color-foreground)]">
                                “{item.query}”
                              </strong>
                            </span>
                            {selected && <CornerDownLeft size={14} className="shrink-0" />}
                          </button>
                        );
                      }
                      const Icon = item.nav.icon;
                      return (
                        <button
                          key={item.nav.path}
                          id={`palette-item-${index}`}
                          role="option"
                          aria-selected={selected}
                          type="button"
                          onMouseEnter={() => setHighlight(index)}
                          onMouseDown={(event) => {
                            event.preventDefault();
                            choosePalette(item);
                          }}
                          onClick={() => choosePalette(item)}
                          className={`flex w-full items-center gap-2.5 rounded-xl border-0 px-2.5 py-2.5 text-left outline-none transition ${
                            selected
                              ? "bg-[var(--color-primary-soft)]"
                              : "bg-transparent"
                          }`}
                        >
                          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--color-surface-subtle)] text-[var(--color-primary)]">
                            <Icon size={15} />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-[13px] font-semibold text-[var(--color-foreground)]">
                              {item.nav.label}
                            </span>
                            <span className="block truncate text-[11px] text-[var(--color-muted)]">
                              {item.nav.subtitle}
                            </span>
                          </span>
                          {item.nav.path === "/enrollment" && pendingCount > 0 && (
                            <PendingBadge count={pendingCount} />
                          )}
                          {selected && (
                            <CornerDownLeft size={14} className="shrink-0 text-[var(--color-muted)]" />
                          )}
                        </button>
                      );
                    })}
                    {paletteItems.length === 0 && (
                      <p className="px-2.5 py-3 text-[13px] text-[var(--color-muted)]">
                        No pages match. Press Enter to search devices.
                      </p>
                    )}
                  </div>
                )}
              </div>

              {searchOpen && (
                <button
                  type="button"
                  className="hidden h-10 w-10 shrink-0 place-items-center rounded-full border-0 bg-transparent text-[var(--color-muted)] outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)] max-[720px]:grid"
                  aria-label="Close search"
                  onClick={() => {
                    setPaletteOpen(false);
                    setSearchOpen(false);
                    searchRef.current?.blur();
                  }}
                >
                  <X size={18} />
                </button>
              )}
              <div className={`flex shrink-0 items-center gap-1.5 ${searchOpen ? "max-[720px]:hidden" : ""}`}>
              <button
                className="grid h-10 w-10 shrink-0 place-items-center rounded-full border-0 bg-transparent text-[var(--color-muted)] outline-none transition hover:bg-[var(--color-surface-subtle)] hover:text-[var(--color-foreground)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                onClick={() =>
                  setTheme((value) => (value === "light" ? "dark" : "light"))
                }
                aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`}
                title="Toggle theme"
              >
                {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
              </button>
              <span className="flex items-center gap-2.5">
                <span
                  className="grid h-9 w-9 shrink-0 place-items-center rounded-full bg-gradient-to-br from-blue-500 to-indigo-600 text-xs font-bold text-white ring-2 ring-[var(--color-primary-soft)]"
                  title={`${admin?.username ?? ""} · ${roleLabel(admin?.role)}`}
                  aria-label={`Signed in as ${admin?.username ?? ""}`}
                >
                  {admin?.username?.slice(0, 1).toUpperCase()}
                </span>
                <span className="hidden leading-tight min-[1101px]:block">
                  <strong className="block max-w-[140px] truncate text-[13px] text-[var(--color-foreground)]">
                    {admin?.username}
                  </strong>
                  <small className="block text-[11px] text-[var(--color-muted)]">
                    {roleLabel(admin?.role)}
                  </small>
                </span>
              </span>
              </div>
            </div>
          </div>
        </header>

        <div className="mx-auto w-full max-w-[1440px] flex-1 px-6 max-[1100px]:px-4 max-[720px]:px-3">
          <div className="py-6 max-[720px]:py-4 max-[720px]:pb-28">{children}</div>
        </div>
        <footer className="mx-auto w-full max-w-[1440px] px-6 pb-28 text-[12px] text-[var(--color-muted)] max-[1100px]:px-4 min-[721px]:pb-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <span>
              LabGuard Admin Console <span className="px-1">·</span> Live fleet operations
            </span>
            <details className="group relative">
              <summary className="cursor-pointer list-none rounded-md px-2 py-1 font-medium text-[var(--color-foreground)] outline-none hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]">
                Windows service diagnostics
              </summary>
              <div className="absolute bottom-full right-0 z-20 mb-2 w-[min(720px,calc(100vw-2rem))] rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-4 shadow-xl">
                <p className="mb-2 text-[12px] leading-relaxed">
                  Run this in PowerShell on the Windows PC where LabGuard Agent failed to start. It includes service configuration and recent Windows events in case the agent log was never created.
                </p>
                <code className="block max-h-32 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-[var(--color-surface-subtle)] p-3 font-mono text-[11px] leading-relaxed text-[var(--color-foreground)] select-all">
                  {WINDOWS_SERVICE_DIAGNOSTIC_COMMAND}
                </code>
                <div className="mt-3 flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => void copyServiceDiagnosticCommand()}
                    className="inline-flex items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-[12px] font-semibold text-[var(--color-foreground)] outline-none hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                  >
                    {diagnosticCopyStatus === "copied" ? (
                      <Check size={14} aria-hidden="true" />
                    ) : (
                      <Copy size={14} aria-hidden="true" />
                    )}
                    {diagnosticCopyStatus === "copied" ? "Copied" : "Copy command"}
                  </button>
                  <span className="text-[11px]" role="status" aria-live="polite">
                    {diagnosticCopyStatus === "failed"
                      ? "Clipboard access failed. Select the command above to copy it."
                      : diagnosticCopyStatus === "copied"
                        ? "Paste it into PowerShell on the affected PC."
                        : ""}
                  </span>
                </div>
                <p className="mb-2 mt-4 text-[12px] leading-relaxed">
                  To show pywin32 host startup errors, run this in Administrator PowerShell. It may stay quiet while the agent runs; press Ctrl+C to stop it and print the host exit code.
                </p>
                <code className="block overflow-x-auto whitespace-pre rounded-lg bg-[var(--color-surface-subtle)] p-3 font-mono text-[11px] leading-relaxed text-[var(--color-foreground)] select-all">
                  {PYWIN32_SERVICE_DEBUG_COMMAND}
                </code>
                <div className="mt-3 flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => void copyServiceDebugCommand()}
                    className="inline-flex items-center gap-2 rounded-lg border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2 text-[12px] font-semibold text-[var(--color-foreground)] outline-none hover:bg-[var(--color-surface-subtle)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
                  >
                    {serviceDebugCopyStatus === "copied" ? (
                      <Check size={14} aria-hidden="true" />
                    ) : (
                      <Copy size={14} aria-hidden="true" />
                    )}
                    {serviceDebugCopyStatus === "copied" ? "Copied debug command" : "Copy debug command"}
                  </button>
                  <span className="text-[11px]" role="status" aria-live="polite">
                    {serviceDebugCopyStatus === "failed"
                      ? "Clipboard access failed. Select the command above to copy it."
                      : serviceDebugCopyStatus === "copied"
                        ? "Run it in Administrator PowerShell on the affected PC."
                        : ""}
                  </span>
                </div>
              </div>
            </details>
          </div>
        </footer>
      </main>

      {/* Floating bottom pill nav (mobile) */}
      <nav
        className="fixed inset-x-3 bottom-[max(0.75rem,env(safe-area-inset-bottom))] z-30 hidden max-[720px]:block"
        aria-label="Primary"
      >
        <div className="mx-auto flex max-w-[430px] items-center justify-between gap-1 rounded-full border border-white/10 bg-slate-950/95 p-1.5 shadow-2xl shadow-slate-950/40 backdrop-blur-xl">
          {bottomNav.map((item) => {
            const Icon = item.icon;
            const active = isActive(item.path);
            const showBadge = item.path === "/enrollment" && pendingCount > 0;
            return (
              <Link
                key={item.path}
                to={item.path}
                aria-label={showBadge ? `${item.label}, ${pendingCount} waiting` : item.label}
                aria-current={active ? "page" : undefined}
                className={`relative flex min-h-[52px] items-center justify-center gap-1.5 rounded-full px-3 outline-none transition-all motion-safe:duration-200 focus-visible:ring-2 focus-visible:ring-blue-400 ${
                  active
                    ? "bg-gradient-to-r from-blue-600 to-indigo-600 text-white shadow-lg shadow-blue-950/50"
                    : "text-slate-400"
                }`}
              >
                <span className="relative grid place-items-center">
                  <Icon size={20} />
                  {showBadge && (
                    <span className="absolute -right-2.5 -top-2">
                      <PendingBadge count={pendingCount} className="h-4 min-w-4 text-[10px]" />
                    </span>
                  )}
                </span>
                {active && (
                  <span className="text-[12px] font-semibold">{item.label}</span>
                )}
              </Link>
            );
          })}
          <button
            type="button"
            onClick={() => setOpen(true)}
            aria-label="Open all navigation"
            aria-expanded={open}
            className={`flex min-h-[52px] items-center justify-center gap-1.5 rounded-full border-0 px-3 outline-none transition-all motion-safe:duration-200 focus-visible:ring-2 focus-visible:ring-blue-400 ${
              open ? "bg-white/10 font-semibold text-white" : "bg-transparent text-slate-400"
            }`}
          >
            <Menu size={20} />
            {open && <span className="text-[12px] font-semibold">More</span>}
          </button>
        </div>
      </nav>
    </div>
  );
}
function AdminEventBridge() {
  const { admin } = useAuth();
  const queryClient = useQueryClient();
  useEffect(() => {
    if (!admin) return;
    const base = (import.meta.env.VITE_API_BASE_URL ?? "").replace(/\/$/, "");
    const stream = new EventSource(`${base}/api/v1/admin/events`, {
      withCredentials: true,
    });
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: ["statuses"] });
      void queryClient.invalidateQueries({ queryKey: ["device-status"] });
      void queryClient.invalidateQueries({ queryKey: ["devices"] });
      void queryClient.invalidateQueries({ queryKey: ["telemetry"] });
      void queryClient.invalidateQueries({ queryKey: ["telemetry-history"] });
      void queryClient.invalidateQueries({ queryKey: ["device-peripherals"] });
      void queryClient.invalidateQueries({ queryKey: ["device-software"] });
      void queryClient.invalidateQueries({ queryKey: ["software"] });
      void queryClient.invalidateQueries({ queryKey: ["software-summary"] });
    };
    const refreshConnection = (event: MessageEvent<string>) => {
      const data = JSON.parse(event.data) as { device_id?: string };
      if (data.device_id) {
        void queryClient.resetQueries({ queryKey: ["telemetry", data.device_id] });
        void queryClient.resetQueries({ queryKey: ["telemetry-history", data.device_id] });
        void queryClient.resetQueries({ queryKey: ["device-peripherals", data.device_id] });
        void queryClient.resetQueries({ queryKey: ["device-software", data.device_id] });
      }
      refresh();
    };
    const refreshTelemetry = () => {
      void queryClient.invalidateQueries({ queryKey: ["telemetry"] });
      void queryClient.invalidateQueries({ queryKey: ["telemetry-history"] });
      void queryClient.invalidateQueries({ queryKey: ["telemetry-summary"] });
    };
    const refreshPeripherals = (event: MessageEvent<string>) => {
      const data = JSON.parse(event.data) as { device_id?: string };
      if (data.device_id) void queryClient.invalidateQueries({ queryKey: ["device-peripherals", data.device_id] });
    };
    const refreshSoftware = (event: MessageEvent<string>) => {
      const data = JSON.parse(event.data) as { device_id?: string };
      void queryClient.invalidateQueries({ queryKey: ["software"] });
      void queryClient.invalidateQueries({ queryKey: ["software-summary"] });
      if (data.device_id) {
        void queryClient.invalidateQueries({ queryKey: ["device-software", data.device_id] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["device-software"] });
      }
    };
    const refreshSoftwareJobs = (event: MessageEvent<string>) => {
      const data = JSON.parse(event.data) as { device_id?: string };
      void queryClient.invalidateQueries({ queryKey: ["software-jobs"] });
      if (data.device_id) void queryClient.invalidateQueries({ queryKey: ["software-jobs", data.device_id] });
    };
    stream.addEventListener("device.status", refresh);
    stream.addEventListener("device.connection", refreshConnection);
    stream.addEventListener("device.telemetry", refreshTelemetry);
    stream.addEventListener("device.peripherals", refreshPeripherals);
    stream.addEventListener("device.screenshot", () => {
      void queryClient.invalidateQueries({ queryKey: ["screenshots"] });
    });
    stream.addEventListener("device.network", () => {
      void queryClient.invalidateQueries({ queryKey: ["network-events"] });
    });
    stream.addEventListener("software.inventory", refreshSoftware);
    stream.addEventListener("software.job", refreshSoftwareJobs);
    const refreshExams = () => {
      void queryClient.invalidateQueries({ queryKey: ["exams"] });
      void queryClient.invalidateQueries({ queryKey: ["exam-report"] });
    };
    stream.addEventListener("exam.updated", refreshExams);
    stream.addEventListener("exam.violation", refreshExams);
    const deviceDeleted = (event: MessageEvent<string>) => {
      const id = (JSON.parse(event.data) as { device_id: string }).device_id;
      queryClient.setQueryData<Device[]>(["devices"], (current) =>
        current?.filter((device) => device.id !== id),
      );
      queryClient.removeQueries({ queryKey: ["device-status", id] });
      queryClient.removeQueries({ queryKey: ["telemetry", id] });
      queryClient.removeQueries({ queryKey: ["telemetry-history", id] });
      void queryClient.invalidateQueries({ queryKey: ["devices"] });
      void queryClient.invalidateQueries({ queryKey: ["statuses"] });
      void queryClient.invalidateQueries({ queryKey: ["rooms"] });
      void queryClient.invalidateQueries({ queryKey: ["room-layout"] });
      void queryClient.invalidateQueries({ queryKey: ["telemetry-summary"] });
      void queryClient.invalidateQueries({ queryKey: ["audit"] });
      window.dispatchEvent(
        new CustomEvent("labguard:device-deleted", {
          detail: { deviceId: id },
        }),
      );
    };
    stream.addEventListener("device.deleted", deviceDeleted);
    return () => stream.close();
  }, [admin, queryClient]);
  return null;
}
function RoutedShell() {
  return (
    <>
      <AdminEventBridge />
      <Shell>
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/devices" element={<DevicesPage />} />
          <Route path="/devices/:id" element={<DeviceDetailPage />} />
          <Route path="/rooms" element={<RoomsPage />} />
          <Route path="/exams" element={<ExamsPage />} />
          <Route path="/cameras" element={<CamerasPage />} />
          <Route path="/enrollment" element={<EnrollmentPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/audit" element={<AuditPage />} />
          <Route
            path="/software"
            element={<SoftwarePage />}
          />
          <Route
            path="/deployment"
            element={<SoftwareDeploymentPage />}
          />
          <Route
            path="/processes"
            element={<ProcessMonitoringPage />}
          />
          <Route
            path="/network"
            element={<NetworkMonitoringPage />}
          />
          <Route path="/usb" element={<UsbMonitoringPage />} />
          <Route
            path="/remote-access"
            element={<FleetRemoteAccessPage />}
          />
          <Route path="/screenshots" element={<ScreenshotMonitoringPage />} />
          <Route path="/files" element={<FilesPage />} />
          <Route path="/gui-preview" element={<GuiPreviewPage />} />
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Shell>
    </>
  );
}
export function App() {
  const { admin } = useAuth();
  return (
    <Routes>
      <Route
        path="/login"
        element={admin ? <Navigate to="/" replace /> : <LoginPage />}
      />
      <Route
        path="*"
        element={
          <Protected>
            <RoutedShell />
          </Protected>
        }
      />
    </Routes>
  );
}
