export type McpSettingsStatus = 'not_configured' | 'disabled' | 'invalid' | 'configured' | 'unsupported';
export type McpSettingsTestStatus = 'connected' | 'failed' | 'changed' | 'cancelled' | 'unsupported' | 'busy';
export interface McpSettingsService { name: string; transport: 'stdio' | 'streamable-http' }
export interface McpSettingsSnapshot { status: McpSettingsStatus; services: McpSettingsService[] }
export interface McpSettingsTestResult { status: McpSettingsTestStatus; tool_count?: number }
export interface McpSettingsBridge {
  getMcpSettingsStatus(): Promise<McpSettingsSnapshot>;
  testMcpSettingsService(name: string): Promise<McpSettingsTestResult>;
}
export interface McpSettingsState {
  loading: boolean;
  status: McpSettingsStatus;
  services: McpSettingsService[];
  results: Record<string, McpSettingsTestResult>;
  testingNames: string[];
  message: string;
}
const emptyState = (): McpSettingsState => ({ loading: false, status: 'unsupported', services: [], results: {}, testingNames: [], message: '' });

/** Owns request freshness for the renderer half; native remains responsible for consent and discovery. */
export class McpSettingsController {
  private generation = 0;
  private active = false;
  private readonly inFlight = new Set<string>();
  state: McpSettingsState = emptyState();

  private readonly bridge: Partial<McpSettingsBridge> | undefined;
  private readonly onChange: (state: McpSettingsState) => void;

  constructor(bridge: Partial<McpSettingsBridge> | undefined, onChange: (state: McpSettingsState) => void = () => {}) {
    this.bridge = bridge;
    this.onChange = onChange;
  }

  private publish(state: McpSettingsState): void { this.state = state; this.onChange(state); }
  private patch(patch: Partial<McpSettingsState>): void { this.publish({ ...this.state, ...patch }); }

  activate(): Promise<void> {
    this.active = true;
    return this.reload();
  }

  deactivate(): void {
    this.active = false;
    this.generation++;
    this.inFlight.clear();
    this.publish(emptyState());
  }

  async reload(): Promise<void> {
    if (!this.active) this.active = true;
    const generation = ++this.generation;
    this.inFlight.clear();
    this.patch({ loading: true, status: 'unsupported', services: [], results: {}, testingNames: [], message: '' });
    const getStatus = this.bridge?.getMcpSettingsStatus;
    if (!getStatus) {
      if (this.active && generation === this.generation) this.patch({ loading: false, status: 'unsupported' });
      return;
    }
    try {
      const snapshot = await getStatus.call(this.bridge);
      if (!this.active || generation !== this.generation) return;
      const services = Array.isArray(snapshot.services) ? snapshot.services
        .filter(service => service && typeof service.name === 'string' && (service.transport === 'stdio' || service.transport === 'streamable-http'))
        .map(service => ({ name: service.name, transport: service.transport })) : [];
      this.patch({ loading: false, status: snapshot.status, services });
    } catch (error) {
      if (!this.active || generation !== this.generation) return;
      this.patch({ loading: false, status: 'invalid', message: "无法读取 MCP 配置状态，请刷新重试。" });
    }
  }

  async test(name: string): Promise<McpSettingsTestResult> {
    if (!this.active || this.state.loading || !this.state.services.some(service => service.name === name)) return { status: 'busy' };
    if (this.inFlight.has(name)) return { status: 'busy' };
    const testService = this.bridge?.testMcpSettingsService;
    if (!testService) {
      const result = { status: 'unsupported' as const };
      this.patch({ results: { ...this.state.results, [name]: result } });
      return result;
    }
    const generation = this.generation;
    this.inFlight.add(name);
    this.patch({ testingNames: [...this.inFlight] });
    let result: McpSettingsTestResult;
    try {
      result = await testService.call(this.bridge, name);
    } catch {
      result = { status: 'failed' };
    }
    if (!this.active || generation !== this.generation) return result;
    this.inFlight.delete(name);
    this.patch({
      results: { ...this.state.results, [name]: result },
      testingNames: [...this.inFlight],
    });
    return result;
  }
}
