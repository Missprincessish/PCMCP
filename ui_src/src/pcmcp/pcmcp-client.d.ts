export class PcmcpError extends Error { status: number; timedOut?: boolean; aborted?: boolean }
export interface PcmcpRequestOptions { signal?: AbortSignal; timeoutMs?: number }
export interface Connection { id: string; type: string; label: string; params: Record<string, unknown>; metrics: string[]; enabled: boolean; has_secret: boolean; created_at: string; last_collected: string | null; last_status: string | null }
export interface MetricInfo { name: string; selected: boolean; requires_secret?: boolean; [k: string]: unknown }
export class PcmcpClient {
  constructor(opts?: { api?: string; storage?: { getItem(k: string): string | null; setItem(k: string, v: string): void; removeItem(k: string): void } | null; fetchImpl?: typeof fetch | null; timeoutMs?: number; healthTimeoutMs?: number });
  readonly paired: boolean; manage: boolean; timeoutMs: number; healthTimeoutMs: number; lastHealthStatus: number;
  available(opts?: PcmcpRequestOptions): Promise<boolean>;
  pair(opts?: { timeoutMs?: number }): Promise<{ manage: boolean }>;
  unpair(): void;
  connectors(opts?: PcmcpRequestOptions): Promise<{ connectors: { type: string; title: string; auth: "none" | "token" | "api_key"; available: boolean }[]; mcp_presets: string[] }>;
  connections(opts?: PcmcpRequestOptions): Promise<{ connections: Connection[] }>;
  availableMetrics(id: string, opts?: PcmcpRequestOptions): Promise<{ metrics: MetricInfo[] }>;
  summary(connection?: string, opts?: PcmcpRequestOptions): Promise<unknown>;
  history(connection: string, metric: string, limit?: number, opts?: PcmcpRequestOptions): Promise<{ history: unknown[] }>;
  changes(opts?: { source?: string; limit?: number; signal?: AbortSignal; timeoutMs?: number }): Promise<{ changes: unknown[] }>;
  sources(opts?: PcmcpRequestOptions): Promise<{ sources: unknown[] }>;
  rules(opts?: PcmcpRequestOptions): Promise<{ rules: unknown[] }>;
  receipts(limit?: number, opts?: PcmcpRequestOptions): Promise<{ receipts: unknown[] }>;
  privacy(opts?: PcmcpRequestOptions): Promise<unknown>;
  reporting(opts?: PcmcpRequestOptions): Promise<any>;
  setReporting(choice: 'on' | 'off'): Promise<any>;
  downloadsTotal(opts?: PcmcpRequestOptions): Promise<{ totals: any[]; never_summed: boolean }>;
  notifications(limit?: number, opts?: PcmcpRequestOptions): Promise<{ notifications: any[] }>;
  states(connectionId: string, opts?: PcmcpRequestOptions): Promise<{ tracked: number }>;
  game(opts?: PcmcpRequestOptions): Promise<any>;
  saveGameConfig(cfg: any): Promise<any>;
  reportingHistory(limit?: number, opts?: PcmcpRequestOptions): Promise<{ history: any[]; note: string }>;
  addConnection(c: { type: string; label: string; params?: Record<string, unknown>; metrics?: string[] }): Promise<Connection>;
  chooseMetrics(id: string, metrics: string[]): Promise<Connection>;
  collect(id: string): Promise<{ results: { connection: string; status: string; detail: string; samples: number }[] }>;
  removeConnection(id: string, purge?: boolean): Promise<unknown>;
  updateMeta(id: string, meta: { label?: string; project?: string }): Promise<Connection>;
  setEnabled(id: string, enabled: boolean): Promise<Connection>;
  addRule(spec: Record<string, unknown>): Promise<unknown>;
  removeRule(id: string): Promise<unknown>;
  enterKey(id: string, opts?: { timeoutMs?: number }): Promise<{ saved: boolean; connection: string; url: string }>;
  saveReport(report: unknown): Promise<{ saved: string }>;
  applyUpdate(): Promise<{ installed: boolean; up_to_date?: boolean; to?: string; error?: string; detail?: string }>;
  health(opts?: PcmcpRequestOptions): Promise<{ ok: boolean; pcmcp?: string; manage?: boolean } | null>;
  update(opts?: PcmcpRequestOptions): Promise<{ current: string; latest: string | null; newer: boolean; checked_at?: string; notes_url?: string | null; error?: string }>;
}
export function statusTag(c: Connection): "pending" | "ok" | "partial" | "skipped" | "error" | "paused" | "unknown";
