export class PcmcpError extends Error {
  status: number;
}
export interface Connection {
  id: string;
  type: string;
  label: string;
  params: Record<string, unknown>;
  metrics: string[];
  enabled: boolean;
  has_secret: boolean;
  created_at: string;
  last_collected: string | null;
  last_status: string | null;
}
export interface MetricInfo {
  name: string;
  selected: boolean;
  requires_secret?: boolean;
  [k: string]: unknown;
}
export class PcmcpClient {
  constructor(opts?: {
    api?: string;
    storage?: {
      getItem(k: string): string | null;
      setItem(k: string, v: string): void;
      removeItem(k: string): void;
    } | null;
    fetchImpl?: typeof fetch | null;
  });
  readonly paired: boolean;
  manage: boolean;
  available(): Promise<boolean>;
  pair(opts?: { timeoutMs?: number }): Promise<{ manage: boolean }>;
  unpair(): void;
  connectors(): Promise<{
    connectors: {
      type: string;
      title: string;
      auth: "none" | "token" | "api_key";
      available: boolean;
    }[];
    mcp_presets: string[];
  }>;
  connections(): Promise<{ connections: Connection[] }>;
  availableMetrics(id: string): Promise<{ metrics: MetricInfo[] }>;
  summary(connection?: string): Promise<unknown>;
  history(connection: string, metric: string, limit?: number): Promise<{ history: unknown[] }>;
  changes(opts?: { source?: string; limit?: number }): Promise<{ changes: unknown[] }>;
  sources(): Promise<{ sources: unknown[] }>;
  rules(): Promise<{ rules: unknown[] }>;
  receipts(limit?: number): Promise<{ receipts: unknown[] }>;
  privacy(): Promise<unknown>;
  reporting(): Promise<any>;
  setReporting(choice: "on" | "off"): Promise<any>;
  downloadsTotal(): Promise<{ totals: any[]; never_summed: boolean }>;
  notifications(limit?: number): Promise<{ notifications: any[] }>;
  states(connectionId: string): Promise<{ tracked: number }>;
  game(): Promise<any>;
  saveGameConfig(cfg: any): Promise<any>;
  reportingHistory(limit?: number): Promise<{ history: any[]; note: string }>;
  addConnection(c: {
    type: string;
    label: string;
    params?: Record<string, unknown>;
    metrics?: string[];
  }): Promise<Connection>;
  chooseMetrics(id: string, metrics: string[]): Promise<Connection>;
  collect(id: string): Promise<{
    results: { connection: string; status: string; detail: string; samples: number }[];
  }>;
  removeConnection(id: string, purge?: boolean): Promise<unknown>;
  updateMeta(id: string, meta: { label?: string; project?: string }): Promise<Connection>;
  setEnabled(id: string, enabled: boolean): Promise<Connection>;
  addRule(spec: Record<string, unknown>): Promise<unknown>;
  removeRule(id: string): Promise<unknown>;
  enterKey(id: string): Promise<string>;
  saveReport(report: unknown): Promise<{ saved: string }>;
  applyUpdate(): Promise<{
    installed: boolean;
    up_to_date?: boolean;
    to?: string;
    error?: string;
    detail?: string;
  }>;
  health(): Promise<{ ok: boolean; pcmcp?: string; manage?: boolean } | null>;
  update(): Promise<{
    current: string;
    latest: string | null;
    newer: boolean;
    checked_at?: string;
    notes_url?: string | null;
    error?: string;
  }>;
}
export function statusTag(
  c: Connection,
): "pending" | "ok" | "partial" | "skipped" | "error" | "paused" | "unknown";
