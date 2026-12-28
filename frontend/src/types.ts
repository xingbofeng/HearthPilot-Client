export type ThemeMode = 'dark' | 'light' | 'system';

export interface StrategyOption {
  key: string;
  label: string;
  deck_code?: string;
}

export interface LogEntry {
  match_id?: string | null;
  seq?: number;
  id?: number;
  t?: string | null;
  ts?: string | null;
  time?: string | null;
  level: string;
  eff_level?: string;
  text?: string;
  msg?: string;
  clean?: string;
  is_phase?: boolean;
}

export interface LogPage<T> {
  seq: number;
  stream_id?: string;
  lines: T[];
  has_more?: boolean;
}

export interface ConcedeConfig {
  enabled: boolean;
  threshold: number;
  rounds: number;
}

export interface ConcedeDetectState extends ConcedeConfig {
  rate: number | null;
  streak: number;
  checked_turn: number | null;
  triggered: boolean;
}

export interface SurrenderLeafCondition {
  type: 'played_or_revealed' | 'played' | 'revealed' | 'start_of_game' | 'turn';
  card?: string[];
  min?: number;
  max?: number;
}

export interface SurrenderDeckRule {
  name: string;
  classes?: string[];
  when: {
    all?: SurrenderLeafCondition[];
    any?: SurrenderLeafCondition[];
  };
}

export interface AutoSurrenderConfig {
  enabled: boolean;
  aliases?: Record<string, string[]>;
  decks: SurrenderDeckRule[];
}

export interface HumanLikeConfig {
  enabled: boolean;
  preset: 'fast' | 'balanced' | 'casual';
  start_emote_enabled?: boolean;
  lethal_emote_enabled?: boolean;
  hand_hover_enabled: boolean;
  minion_hover_enabled: boolean;
  board_click_enabled: boolean;
  think_hand_hover_enabled: boolean;
  fakeout_enabled?: boolean;
  reset_mouse_to_corner: boolean;
  post_delay_min: number;
  post_delay_max: number;
  hover_min: number;
  hover_max: number;
  minion_hover_min: number;
  minion_hover_max: number;
  drag_ratio: number;
  seed?: number;
}

export interface DelaysConfig {
  mulligan_ready_delay_seconds: number;
  mulligan_post_ocr_delay_seconds: number;
  mulligan_retry_delay_seconds: number;
  post_action_delay_seconds: number;
  draw_extra_delay_per_card_seconds: number;
  discover_target_delay_seconds: number;
  ocr_preprocess_scale?: number;
}

export interface RankStopConfig {
  enabled: boolean;
  mode: string;
  action: string;
  legend_number: number;
  triggered?: boolean;
  stop_reason?: string | null;
}

export interface ResidentConfig {
  enabled: boolean;
  state: string;
  mode: string;
  stale_in_game_seconds: number;
  warn_seconds: number;
  max_restarts: number;
  dry_run: boolean;
  restarts_total?: number;
}

export interface SelfCheckItem {
  key: string;
  label: string;
  status: 'ok' | 'warn' | 'fail' | string;
  detail: string;
  hint?: string;
  required?: boolean;
  purpose?: string;
}

export interface SelfCheckResult {
  ok: boolean;
  summary: string;
  failed: number;
  warned: number;
  passed: number;
  total: number;
  python?: string;
  platform?: string;
  checked_at?: string;
  items: SelfCheckItem[];
}

export interface LiveServiceItem {
  key: string;
  label: string;
  running: boolean;
  detail: string;
}

export interface MacPermissionsState {
  platform?: string;
  accessibility: boolean;
  screen: boolean;
  /** macOS 产品版本号（如 "27.3"），由桌面主进程通过 sw_vers 读取；非 macOS 为空。 */
  macosVersion?: string;
}

export interface StatusSnapshot {
  started_at?: number;
  advising?: boolean;
  match?: {
    id: string;
    arena?: boolean;
    combat_strategy?: string;
    stop_after_game?: boolean;
    standby?: boolean;
    fsm_state?: string;
    state_label?: string;
    turn?: number;
    our_turn?: boolean;
    mulligan?: boolean;
    recommendation?: string | null;
    window: {
      x: number;
      y: number;
      width: number;
      height: number;
      frame?: { x: number; y: number; width: number; height: number };
    } | null;
  } | null;
  server_time: string;
  uptime_seconds: number;
  version: { name: string; version: string; label: string };
  is_admin?: boolean;
  hs_elevated?: boolean | null;
  hs_window_size?: { width: number; height: number } | null;
  running: boolean;
  starting: boolean;
  phase: 'idle' | 'waiting' | 'playing' | 'stopping' | 'finished' | string;
  stopped_by: string | null;
  stop_after_game: boolean;
  state: string;
  state_label: string;
  in_game: boolean;
  games: number;
  wins: number;
  concede_count: number;
  win_rate: number;
  total_games?: number;
  total_wins?: number;
  total_concede_count?: number;
  total_win_rate?: number;
  game_elapsed_sec: number;
  schedule_start: string | null;
  schedule_end: string | null;
  concede: ConcedeConfig;
  concede_detect: ConcedeDetectState;
  auto_surrender: AutoSurrenderConfig;
  surrenders?: {
    triggered: boolean;
    hit: string | null;
    compile_errors: Array<{ path?: string; message?: string }>;
    facts?: {
      generation?: number;
      played?: Array<{ card_id: string; side: string; round: number }>;
      revealed?: Array<{ card_id: string; side: string; round: number }>;
    };
  };
  rank_stop: RankStopConfig;
  human_like: HumanLikeConfig;
  liveness?: {
    enabled: boolean;
    status: string;
    process: string;
    in_game: boolean;
    alert: string | null;
  };
  resident: ResidentConfig;
  name_match?: {
    config: string;
    players: Record<string, string>;
    matched: boolean | null;
  };
  delays: DelaysConfig;
  strategy: { key: string; label: string };
  strategy_options: StrategyOption[];
  box_dom?: {
    enabled: boolean;
    port?: number;
    dom_only?: boolean;
    ocr_fallback?: boolean;
    exe_path?: string;
  };
  box_status?: {
    running: boolean;
    hung?: boolean;
    cdp_ready: boolean;
    port: number;
    exe_path: string;
  };
  box_context?: {
    connected: boolean;
    win_rate?: number | null;
    deck_name?: string;
    my_btag?: string;
  } | null;
  config: { name: string; log_root: string };
  last_error: string | null;
  last_summary: string | null;
  hotkey_ok: boolean;
  hotkey_label?: string;
  theme_mode?: ThemeMode | null;
  live_services?: LiveServiceItem[];
  permissions?: MacPermissionsState;
  training_running?: boolean;
  active_inference_model?: ActiveInferenceModelBrief | null;
  enter_battle?: {
    running?: boolean;
    stage?: string;
    ok?: boolean | null;
    message?: string;
  };
  restart_hs?: {
    running?: boolean;
    stage?: string;
    ok?: boolean | null;
    message?: string;
  };
  arena?: ArenaBriefStatus;
}

export type ArenaMode = 'underground' | 'normal';
export type ArenaDraftSource = 'fusion' | 'firestone' | 'hsreplay' | 'hsbox';

export interface ArenaSourceScoreItem {
  key: 'firestone' | 'hsreplay' | 'hsbox' | string;
  label: string;
  short_label: string;
  score: number;
  win_rate?: number | null;
  impact?: number | null;
  high_win_pick_rate?: number | null;
  num_games?: number;
  weight?: number;
  active?: boolean;
  metric?: string;
  class_rank?: number | null;
}

export interface ArenaDraftSourceOption {
  key: ArenaDraftSource;
  label: string;
  disabled?: boolean;
  hint?: string;
}

export interface ArenaCapabilities {
  underground_enabled: boolean;
  auto_battle_enabled: boolean;
  hsbox_draft_enabled: boolean;
}

export interface ArenaBriefStatus {
  running: boolean;
  starting?: boolean;
  advising_only?: boolean;
  auto_battle?: boolean;
  combat_strategy?: string;
  stop_after_game?: boolean;
  stage: string;
  stage_label: string;
  stage_note?: string;
  arena_mode: ArenaMode;
  draft_source?: ArenaDraftSource;
  hero_class: string;
  hero_class_zh: string;
  drafted_count: number;
  arena_wins?: number;
  arena_losses?: number;
  matches_played: number;
  matches_won: number;
  last_error?: string | null;
  stopped_reason?: string;
  draft_overlay?: {
    phase: string;
    window: NonNullable<StatusSnapshot['match']>['window'];
    mana_curve?: Record<string, number>;
    cards: Array<
      Pick<
        ArenaCandidateEvalItem,
        'slot' | 'name_zh' | 'base_winrate' | 'sample_games' | 'final_score' | 'chosen'
      > &
        Partial<
          Pick<
            ArenaCandidateEvalItem,
            'base_score' | 'curve_delta' | 'synergy_delta' | 'fit_notes' | 'class_rank' | 'package_cards' | 'cost' | 'source' | 'source_scores' | 'win_rate_metric' | 'data_source_note'
          >
        >
    >;
  } | null;
}

export interface ArenaConfig {
  arena_mode: ArenaMode;
  draft_source: ArenaDraftSource;
  auto_battle: boolean;
  auto_new_ticket: boolean;
  auto_buy_ticket_gold: boolean;
  combat_strategy: string;
}

export interface ArenaClassTierItem {
  hero_class: string;
  name_zh: string;
  win_rate: number;
  raw_weighted_win_rate: number;
  score_100: number;
  rank: number;
  sample_games: number;
  card_count: number;
}

export interface ArenaPublicStatsInfo {
  loaded: boolean;
  warming?: boolean;
  source: string;
  url: string;
  card_count: number;
  package_count: number;
  meta_period_id: number | null;
  selected_params?: string[];
  data_arena_mode?: ArenaMode | null;
  data_window_label?: string;
  data_source_label?: string;
  updated_at: string | null;
  cache_age_hours: number | null;
  class_tiers: ArenaClassTierItem[];
  last_error?: string;
  sources?: {
    firestone?: ArenaPublicStatsInfo;
    hsreplay?: ArenaPublicStatsInfo;
  };
}

export interface ArenaPackageCardBrief {
  card_id: string;
  name_zh: string;
  cost: number | null;
}

export interface ArenaCandidateEvalItem {
  slot: number;
  card_id: string;
  name_zh: string;
  hero_class: string;
  hero_class_zh: string;
  card_type: string;
  cost: number | null;
  rarity: string;
  package_cards: ArenaPackageCardBrief[];
  base_winrate: number | null;
  win_rate_metric?: 'drawn' | 'deck' | 'class' | 'none' | string;
  data_source_note?: string;
  sample_games: number;
  base_score?: number | null;
  package_score: number | null;
  curve_delta: number;
  synergy_delta: number;
  final_score: number;
  class_rank?: number | null;
  fit_notes?: string[];
  source: string;
  source_scores?: ArenaSourceScoreItem[];
  notes: string[];
  chosen: boolean;
}

export interface ArenaDraftDecisionView {
  phase: string;
  provider_id?: string;
  chosen_slot: number;
  chosen_card_id: string;
  chosen_name_zh: string;
  reason: string;
  degraded: boolean;
  cut_card_ids?: string[];
  evaluations: ArenaCandidateEvalItem[];
}

export interface ArenaDeckRow {
  card_id: string;
  name_zh: string;
  cost: number;
  count: number;
  rarity: string;
  card_type: string;
}

export interface ArenaRunnerSnapshot {
  stage: string;
  stage_label: string;
  stage_note: string;
  arena_mode: ArenaMode;
  draft_source?: ArenaDraftSource;
  advising_only: boolean;
  auto_battle: boolean;
  auto_new_ticket: boolean;
  auto_buy_ticket_gold?: boolean;
  combat_strategy: string;
  stop_after_game: boolean;
  stopped_reason: string;
  hero_class: string;
  hero_class_zh: string;
  draft_mode_log: string;
  drafted_count: number;
  drafted_cards: string[];
  deck_rows: ArenaDeckRow[];
  mana_curve: Record<string, number>;
  arena_wins: number;
  arena_losses: number;
  matches_played: number;
  matches_won: number;
  picks_made: number;
  started_at: number | null;
  last_decision: ArenaDraftDecisionView | null;
  last_decision_ts: number | null;
}

export interface ArenaStatusResponse {
  ok: boolean;
  running: boolean;
  starting: boolean;
  advising_only: boolean;
  config: ArenaConfig;
  capabilities?: ArenaCapabilities;
  draft_source_options?: ArenaDraftSourceOption[];
  combat_strategy_options: Array<{ key: string; label: string }>;
  runner: ArenaRunnerSnapshot | null;
  public_stats: ArenaPublicStatsInfo;
  ocr?: { ready: boolean; warming: boolean };
  last_error: string | null;
}

export interface ActiveInferenceModelBrief {
  id: string;
  display_name: string;
  source: 'official' | 'trained' | 'imported' | 'restored' | string;
  source_label: string;
  filename: string;
  location_display: string;
}

export interface TrainingHardwareInfo {
  cpu_brand: string;
  ram_gb: number;
  hardware_label: string;
  torch_ok: boolean;
  torch_version: string;
  torch_cuda_version?: string;
  device: 'mps' | 'cuda' | 'cpu' | string;
  gpu_name: string;
  nvidia_gpu_name?: string;
  nvidia_driver_version?: string;
  cuda_upgrade_recommended?: boolean;
  device_badge: string;
  start_button_device: string;
}

export interface TrainingCudaUpgradeStatus {
  ok: boolean;
  running: boolean;
  succeeded: boolean;
  error?: string | null;
  logs: string[];
  progress?: {
    phase: 'preparing' | 'downloading' | 'installing' | 'verifying';
    downloaded_bytes: number | null;
    total_bytes: number | null;
  } | null;
  finished_at?: number | null;
}

export interface TrainingEnvComponent {
  key: string;
  label: string;
  ready: boolean;
  detail: string;
}

export interface TrainingEnvironmentOverview {
  ready: boolean;
  online_ready: boolean;
  offline_ready: boolean;
  hardware: TrainingHardwareInfo;
  components: TrainingEnvComponent[];
  missing: string[];
  missing_labels: string[];
  summary: string;
}

export interface BuiltinDeckItem {
  name: string;
  code: string;
  hero_class: string;
  hero_class_zh: string;
  format_code: number;
  format_zh: string;
  total_cards: number;
  unique_cards: number;
}

export interface DeckCardRow {
  id: string;
  dbf_id: number;
  name: string;
  cost: number;
  count: number;
  rarity: string;
  type: string;
  card_class: string;
  owner_id?: string;
  owner_name?: string;
}

export interface MissingDeckCard {
  id: string;
  dbf_id: number;
  name: string;
  cost: number;
  count: number;
  sideboard?: boolean;
}

export interface LiveDeckBoundModelBrief {
  id: string;
  display_name: string;
  checkpoint_path: string;
  bound_deck_name: string;
  eval_report?: PairedEvaluationReport | null;
}

export interface LiveDeckPreflightResult {
  ok: boolean;
  status: 'bound_custom' | 'builtin_matched' | 'ood_standard' | 'missing_cards' | 'no_deck' | 'invalid_code';
  mode: 'auto' | 'builtin' | 'custom';
  source: 'decks_log' | 'custom' | 'builtin' | 'none';
  deck_name: string;
  deck_code: string;
  deck_signature: string;
  hero_class: string;
  hero_class_zh: string;
  format_code: number;
  format_zh: string;
  total_cards: number;
  supported_cards: number;
  missing_unique_count: number;
  missing_total_count: number;
  missing_cards: MissingDeckCard[];
  pool_ok: boolean;
  facts_checked: boolean;
  in_builtin_pool: boolean;
  builtin_deck_name: string;
  builtin_strategy_key: string;
  bound_model: LiveDeckBoundModelBrief | null;
  decks_log_available: boolean;
  decks_log_count: number;
  message: string;
  error?: string;
}

export interface DecodedDeckDetail {
  ok?: boolean;
  name: string;
  code: string;
  raw_code?: string;
  hero_class: string;
  hero_class_zh: string;
  format_code: number;
  format_zh: string;
  total_cards: number;
  unique_cards: number;
  cards: DeckCardRow[];
  sideboards: DeckCardRow[];
  simulator_verified?: boolean;
  error?: string;
}

export interface DeckValidationResponse {
  ok: boolean;
  error?: string;
  summary?: string;
  simulator_checked: boolean;
  simulator_note?: string;
  decks: DecodedDeckDetail[];
}

export interface TrainingPlanRecommendation {
  mode: 'online' | 'offline';
  device: string;
  budget_minutes: number;
  games_per_round: number;
  seeds_per_round: number;
  rounds: number;
  total_games: number;
  min_games_per_round: number;
  estimated_minutes: number;
  exceeds_budget: boolean;
  calibrated: boolean;
  sec_per_game: number;
}

export interface TrainingLogLine {
  seq: number;
  ts: number;
  time_str: string;
  tag: string;
  message: string;
}

export interface TrainingRoundMetric {
  round: number;
  games: number;
  steps?: number;
  policy_steps: number;
  pg_loss: number;
  vf_loss: number;
  entropy: number;
  lr: number;
  sim_seconds?: number;
  round_seconds: number;
  sec_per_game?: number;
}

export interface TrainingJobStatus {
  status: 'idle' | 'running' | 'paused' | 'completed' | 'stopped' | 'failed';
  run_id: string;
  model_id: string;
  model_name: string;
  mode: 'online' | 'offline';
  device: string;
  round: number;
  total_rounds: number;
  completed_rounds: number;
  percent: number;
  stage: number;
  stage_label: string;
  games_done: number;
  games_target: number;
  total_games: number;
  current_text: string;
  budget_minutes: number;
  started_at: number | null;
  finished_at: number | null;
  paused_at?: number | null;
  elapsed_sec: number;
  pause_requested?: boolean;
  can_resume?: boolean;
  stopped_by_budget: boolean;
  stopped_by_user: boolean;
  saved_checkpoint: string;
  saved_checkpoint_display: string;
  primary_deck_label: string;
  opponent_label: string;
  start_model_id: string;
  auto_eval_and_bind?: boolean;
  auto_bind_threshold_wr?: number;
  post_bind_phase?: '' | 'evaluating' | 'bound' | 'not_met' | 'skipped' | string;
  post_bind_summary?: string;
  custom_deck_code?: string;
  error: string;
  metrics_history: TrainingRoundMetric[];
  logs: TrainingLogLine[];
}

export interface PairedSeatStats {
  before_wins: number;
  before_games: number;
  before_winrate: number;
  after_wins: number;
  after_games: number;
  after_winrate: number;
}

export interface PairedMatchupStats {
  deck: string;
  games: number;
  before_wins: number;
  after_wins: number;
}

export interface EvaluationModelDetails {
  draws: number;
  losses: number;
  errors: number;
  missing: number;
  avg_decision_ms: number | null;
  avg_turns: number | null;
}

export interface PairedEvaluationReport {
  eval_id: string;
  created_at: number;
  before_model_id: string;
  before_model_name: string;
  after_model_id: string;
  after_model_name: string;
  scope: 'run' | 'deck' | 'pool' | string;
  scope_label: string;
  primary_deck_label: string;
  opponent_label: string;
  games_per_model: number;
  valid_games: number;
  before_wins: number;
  after_wins: number;
  before_winrate: number;
  after_winrate: number;
  delta_pp: number;
  verdict: 'improved' | 'regressed' | 'inconclusive';
  verdict_label: string;
  mcnemar_p: number;
  before_ci95: [number | null, number | null];
  after_ci95: [number | null, number | null];
  first_player: PairedSeatStats;
  second_player: PairedSeatStats;
  flipped_l_to_w: number;
  flipped_w_to_l: number;
  both_win: number;
  both_lose: number;
  avg_decision_ms: number;
  elapsed_sec: number;
  device: string;
  first_seed?: number;
  details?: {
    before: EvaluationModelDetails;
    after: EvaluationModelDetails;
    valid_seeds: number;
    mirrored_seeds: number;
    delta_ci95: [number, number] | null;
    by_primary: PairedMatchupStats[];
    by_opponent: PairedMatchupStats[];
  };
}

export interface TrainingCurveRound {
  round: number;
  model_id: string | null;
  games: number | null;
  cumulative_games: number | null;
  benchmark: PairedEvaluationReport | null;
  deep_benchmark?: PairedEvaluationReport | null;
}

export interface TrainingCurveMetricPoint extends TrainingRoundMetric {
  cumulative_games?: number | null;
}

export interface TrainingLearningCurve {
  run_model_id: string;
  baseline_id: string;
  baseline_name: string;
  has_matchups: boolean;
  can_benchmark: boolean;
  games_per_model: number;
  rounds: TrainingCurveRound[];
  metrics_history?: TrainingCurveMetricPoint[];
  sample_rounds?: number[];
  pending_sample_rounds?: number[];
}

export interface EvaluationBatchStatus {
  run_model_id: string;
  total: number;
  completed: number;
  current_round: number;
  rounds: number[];
}

export interface EvaluationJobStatus {
  status: 'idle' | 'running' | 'completed' | 'stopped' | 'failed';
  eval_id: string;
  before_model_id: string;
  after_model_id: string;
  scope: 'run' | 'deck' | 'pool' | string;
  games_per_model: number;
  games_done: number;
  games_total: number;
  percent: number;
  stage_text: string;
  started_at: number | null;
  finished_at: number | null;
  error: string;
  report: PairedEvaluationReport | null;
  batch?: EvaluationBatchStatus | null;
}

export interface OfficialBundleProgress {
  phase: 'preparing' | 'downloading' | 'extracting' | 'verifying' | 'activating' | 'done' | string;
  downloaded_bytes: number | null;
  total_bytes: number | null;
  percent: number | null;
  speed_mb_s?: number | null;
}

export interface OfficialBundleStatus {
  ok: boolean;
  supported: boolean;
  installed: boolean;
  ready: boolean;
  verified?: boolean;
  is_active: boolean;
  model_id: string;
  display_name: string;
  work_root: string;
  checkpoints_dir: string;
  tokenizer_path: string;
  base_checkpoint_path: string;
  missing_files: string[];
  corrupt_files: string[];
  model_count: number;
  expected_count: number;
  total_bytes: number;
  size_mb: number;
  archive_size_mb: number;
  version_label: string;
  running: boolean;
  succeeded: boolean;
  error?: string | null;
  logs: string[];
  progress?: OfficialBundleProgress | null;
  finished_at?: number | null;
}

export interface ManagedModelItem {
  id: string;
  display_name: string;
  source: 'official' | 'trained' | 'imported' | 'restored' | 'portable' | string;
  source_label: string;
  recommended: boolean;
  is_active_inference: boolean;
  is_portable?: boolean;
  is_official_ensemble?: boolean;
  trainable?: boolean;
  custom_layers?: string[];
  checkpoint_path: string;
  location_display: string;
  filename: string;
  size_bytes: number;
  size_mb: number;
  created_at: number;
  primary_deck_label: string;
  opponent_label: string;
  rounds: number;
  planned_rounds?: number;
  total_games: number;
  start_model_id: string;
  has_run_backup: boolean;
  run_id?: string;
  can_resume?: boolean;
  resume_status?: string;
  has_saved_eval: boolean;
  eval_report: PairedEvaluationReport | null;
  bound_deck_code?: string;
  bound_deck_name?: string;
  bound_deck_signature?: string;
  bound_hero_class?: string;
  bound_auto_switch?: boolean;
}

export interface TrainingJobEvalSummary {
  eval_id: string;
  before_winrate: number | null;
  after_winrate: number | null;
  delta_pp: number | null;
  verdict: 'improved' | 'regressed' | 'inconclusive' | string;
  verdict_label: string;
  valid_games: number;
}

export interface TrainingJobSummary {
  run_id: string;
  model_id: string;
  display_name: string;
  source: string;
  status: 'running' | 'paused' | 'completed' | 'stopped' | 'failed' | string;
  status_label: string;
  pause_requested?: boolean;
  is_live_run: boolean;
  mode: 'online' | 'offline' | string;
  mode_label: string;
  device: string;
  created_at: number;
  updated_at: number;
  elapsed_sec: number;
  budget_minutes: number;
  round: number;
  completed_rounds: number;
  total_rounds: number;
  games_per_round: number;
  total_games: number;
  percent: number;
  stage_label: string;
  current_text: string;
  start_model_id: string;
  start_model_name: string;
  deck_source: 'builtin' | 'custom' | string;
  builtin_target: string;
  primary_deck: string;
  primary_deck_label: string;
  custom_deck_code: string;
  opponent_mode: 'auto' | 'builtin' | 'paste' | string;
  opponent_builtin_names: string[];
  opponent_paste_codes: string;
  opponent_label: string;
  rollout_dir: string;
  lr: number;
  rollout_k: number;
  update_epochs: number;
  latest_metrics: Record<string, number> | null;
  can_resume: boolean;
  has_model: boolean;
  has_logs: boolean;
  is_active_inference: boolean;
  eval_summary: TrainingJobEvalSummary | null;
  error: string;
}

export interface EvaluationJobSummary {
  eval_id: string;
  display_name?: string;
  status: 'running' | 'completed' | 'stopped' | 'failed' | string;
  status_label: string;
  is_live_eval: boolean;
  created_at: number;
  before_model_id: string;
  before_model_name: string;
  after_model_id: string;
  after_model_name: string;
  scope: 'run' | 'deck' | 'pool' | string;
  scope_label: string;
  primary_deck_label: string;
  opponent_label: string;
  games_per_model: number;
  games_done: number;
  games_total: number;
  percent: number;
  stage_text: string;
  device: string;
  first_seed: number;
  rollout_k: number;
  elapsed_sec: number;
  has_report: boolean;
  valid_games: number;
  before_wins: number;
  after_wins: number;
  before_winrate: number | null;
  after_winrate: number | null;
  delta_pp: number | null;
  verdict: 'improved' | 'regressed' | 'inconclusive' | '' | string;
  verdict_label: string;
  mcnemar_p: number | null;
  flipped_l_to_w: number;
  flipped_w_to_l: number;
  first_player: PairedSeatStats | null;
  second_player: PairedSeatStats | null;
  avg_decision_ms: number | null;
  error: string;
}

export interface TrainingOverviewResponse {
  ok: boolean;
  environment: TrainingEnvironmentOverview;
  builtin_decks: BuiltinDeckItem[];
  models: ManagedModelItem[];
  jobs?: TrainingJobSummary[];
  eval_jobs?: EvaluationJobSummary[];
  active_inference_model: ManagedModelItem | null;
  official_bundle?: OfficialBundleStatus;
  training: TrainingJobStatus;
  evaluation: EvaluationJobStatus;
  default_plan: TrainingPlanRecommendation;
}

export interface RegionsPreviewResponse {
  ok: boolean;
  error?: string;
  image?: string;
  width?: number;
  height?: number;
  dpi?: number;
  checks?: Array<{
    key: string;
    label: string;
    status: 'ok' | 'warn' | 'fail' | string;
    detail: string;
    hint?: string;
    required?: boolean;
  }>;
  regions?: Array<{
    key: string;
    label: string;
    box: number[];
    screen_box?: number[];
    in_bounds?: boolean;
    color?: string;
  }>;
  generated_at?: string;
}

export interface CustomPilotEngineItem {
  id: string;
  name: string;
  source_type: 'zip' | 'git' | string;
  source_label: string;
  source_url: string;
  branch: string;
  root_path: string;
  root_rel: string;
  is_active: boolean;
  dll_ready: boolean;
  has_csproj: boolean;
  csharp_feature_diff: boolean;
  checkpoints: string[];
  checkpoint_count: number;
  size_mb: number;
  created_at: number;
}

export interface HearthPilotEndpointInfo {
  ok: boolean;
  environment: {
    ready: boolean;
    summary: string;
    hint: string;
    device: string;
    checkpoint: string;
    checkpoints: string[];
    worker_dll: string;
    dotnet_bin: string;
    pilot_root: string;
    is_custom_pilot_root?: boolean;
  };
  config: {
    pilot_root: string;
    checkpoint: string;
    device: string;
    dotnet_bin: string;
    ev_rerank_top: number;
    ev_prior_lambda: number;
    deck_file: string;
    deck_match_mode?: 'auto' | 'builtin' | 'custom' | string;
    custom_deck_code?: string;
    custom_deck_name?: string;
  };
  custom_engines?: CustomPilotEngineItem[];
}

export interface EnvMirrorOption {
  key: 'tuna' | 'ustc' | 'official' | string;
  label: string;
  label_en?: string;
  pypi_index: string;
}

export interface EnvComponentStatus {
  key: string;
  label: string;
  label_en?: string;
  ready: boolean;
  optional?: boolean;
  detail: string;
}

export interface EnvStatusResponse {
  pilot_ready?: boolean;
  ok: boolean;
  ready: boolean;
  project_root: string;
  default_mirror: string;
  mirrors: EnvMirrorOption[];
  components: EnvComponentStatus[];
  summary: string;
  permissions?: MacPermissionsState;
  installer?: {
    running: boolean;
    mirror: string;
    logs: string[];
    last_error: string | null;
    started_at: number | null;
    finished_at: number | null;
  };
}

export interface DeckClassMeta {
  code: string;
  name: string;
  color: string;
}

export interface ExternalPluginItem {
  key: string;
  id: string;
  name: string;
  source_type: 'local_dir' | 'zip_installed' | 'http' | string;
  location: string;
  version: string;
  entrypoint?: string;
  deck_name?: string;
  deck_code?: string;
  timeout_ms: number;
  enabled: boolean;
  mounted_at?: number;
}

export interface BuiltinRuleStrategyItem {
  key: string;
  label: string;
}

export interface PluginsOverviewResponse {
  ok: boolean;
  error?: string;
  message?: string;
  plugins_home?: string;
  template_dir?: string;
  plugins: ExternalPluginItem[];
  builtin_rules: BuiltinRuleStrategyItem[];
}

export const HS_CLASSES: DeckClassMeta[] = [
  { code: 'MAGE', name: '法师', color: '#3b82f6' },
  { code: 'SHAMAN', name: '萨满', color: '#2563eb' },
  { code: 'WARRIOR', name: '战士', color: '#dc2626' },
  { code: 'DEATHKNIGHT', name: '死骑', color: '#0891b2' },
  { code: 'DEMONHUNTER', name: '恶魔猎手', color: '#059669' },
  { code: 'PALADIN', name: '圣骑士', color: '#d97706' },
  { code: 'DRUID', name: '德鲁伊', color: '#ea580c' },
  { code: 'ROGUE', name: '潜行者', color: '#64748b' },
  { code: 'PRIEST', name: '牧师', color: '#0284c7' },
  { code: 'WARLOCK', name: '术士', color: '#be123c' },
  { code: 'HUNTER', name: '猎人', color: '#16a34a' },
];

export function inferDeckClass(keyOrLabel: string): DeckClassMeta {
  const clean = keyOrLabel.replace(/^hearthpilot:/, '').replace(/^HearthPilot\s*·\s*/, '').trim();
  const last = clean.slice(-1);
  if (last === '法') return HS_CLASSES[0];
  if (last === '萨') return HS_CLASSES[1];
  if (last === '战') return HS_CLASSES[2];
  if (last.toUpperCase() === 'K' || clean.includes('死骑')) return HS_CLASSES[3];
  if (last === '瞎') return HS_CLASSES[4];
  if (last === '骑') return HS_CLASSES[5];
  if (last === '德') return HS_CLASSES[6];
  if (last === '贼') return HS_CLASSES[7];
  if (last === '牧') return HS_CLASSES[8];
  if (last === '术') return HS_CLASSES[9];
  if (last === '猎') return HS_CLASSES[10];
  return { code: 'OTHER', name: '通用', color: '#64748b' };
}

// ---------------- Sample & Hard-Case Library (样本与错题库) ----------------
export type SampleChannel = 'hearthpilot' | 'hsbox' | 'sdk' | 'offline_import' | string;
export type SampleResult = 'WON' | 'LOST' | 'CONCEDED' | 'INCOMPLETE' | 'UNKNOWN' | string;

export interface SampleAnalysisPayload {
  match_id?: string;
  attribution?: string;
  key_turn?: number;
  add_to_benchmark?: boolean;
  root_cause?: string;
  summary?: string;
  recommended_play?: string;
  [key: string]: unknown;
}

export interface SampleMatchSummary {
  match_id: string;
  created_at: number;
  updated_at: number;
  duration_sec: number;
  channel: SampleChannel;
  channel_label: string;
  source_mode: string;
  strategy_key: string;
  strategy_label: string;
  model_name: string;
  game_mode: string;
  my_class: string;
  my_class_zh: string;
  opp_class: string;
  opp_class_zh: string;
  my_deck_name: string;
  opp_archetype: string;
  my_deck_code: string;
  opp_deck_code: string;
  opp_deck_confidence: number;
  going_first: boolean | null;
  result: SampleResult;
  turns: number;
  steps_count: number;
  min_winrate: number | null;
  max_winrate: number | null;
  final_winrate: number | null;
  max_winrate_drop: number;
  max_drop_turn: number;
  max_drop_step: number;
  anomaly_count: number;
  quality_tags: string[];
  starred: boolean;
  in_benchmark: boolean;
  attribution: string;
  attribution_label: string;
  title: string;
  notes: string;
  analysis: SampleAnalysisPayload | null;
  disk_bytes: number;
}

export interface SampleBoardMinion {
  slot: number;
  entity_id?: number;
  card_id: string;
  name_zh: string;
  atk: number;
  hp: number;
  max_hp?: number;
  taunt?: boolean;
  divine_shield?: boolean;
  stealth?: boolean;
  frozen?: boolean;
  poisonous?: boolean;
  reborn?: boolean;
  windfury?: boolean;
  dormant?: number;
  can_attack?: boolean;
  is_location?: boolean;
  durability?: number;
}

export interface SampleHandCard {
  slot: number;
  entity_id?: number;
  card_id: string;
  name_zh: string;
  card_type?: string;
  cost: number;
  can_use?: boolean;
  is_coin?: boolean;
}

export interface SampleBoardSide {
  hero_class: string;
  hero_class_zh: string;
  card_id?: string;
  hp: number;
  max_hp?: number;
  armor: number;
  atk: number;
  mana?: number;
  max_mana?: number;
  hand_count: number;
  deck_count: number;
  weapon?: { card_id: string; name_zh: string; atk: number; hp?: number; durability?: number; max_hp?: number } | null;
  hero_power?: { card_id: string; name_zh: string; cost: number; exhausted: boolean } | null;
  secrets?: string[];
  secrets_count?: number;
  hand?: SampleHandCard[];
  board: SampleBoardMinion[];
}

export interface SampleStepRecord {
  step_index: number;
  ts: number;
  turn: number;
  phase: string;
  channel: string;
  action_type: string;
  action_text: string;
  raw_instruction?: string;
  plan_line?: string;
  winrate: number | null;
  winrate_delta: number | null;
  lethal?: boolean;
  latency_ms?: number | null;
  candidates?: Array<{ action: string; winrate?: number | null; note?: string }>;
  board?: {
    me?: SampleBoardSide;
    opponent?: SampleBoardSide;
    choices?: Array<{ slot: number; entity_id?: number; card_id: string; name_zh: string }>;
  };
}

export interface SampleMatchDetail extends SampleMatchSummary {
  concede_reason?: string;
  anomalies: Array<{ ts: number; turn: number; kind: string; detail: string }>;
  own_seen_cards: Array<{ card_id: string; name_zh: string }>;
  opp_seen_cards: Array<{ card_id: string; name_zh: string }>;
  steps: SampleStepRecord[];
}

export interface SampleStorageStats {
  total_matches: number;
  starred_matches: number;
  benchmark_matches: number;
  hard_case_matches: number;
  total_bytes: number;
  total_mb: number;
  max_unstarred_matches: number;
  max_total_mb: number;
  active_recording: string | null;
  by_channel: Record<string, number>;
}

export interface SamplesListResponse {
  ok: boolean;
  total: number;
  limit: number;
  offset: number;
  items: SampleMatchSummary[];
  stats: SampleStorageStats;
  attribution_options?: Array<{ key: string; label: string }>;
  channel_options?: Array<{ key: string; label: string }>;
  error?: string;
}

export interface SampleTrainingHandoff {
  ok: boolean;
  match_id: string;
  my_class: string;
  my_class_zh: string;
  my_deck_name: string;
  my_deck_code: string;
  opp_class: string;
  opp_class_zh: string;
  opp_archetype: string;
  opp_deck_code: string;
  opp_deck_confidence: number;
  suggested_rounds: number;
  suggested_games_per_round: number;
  can_direct_train: boolean;
  error?: string;
}

export interface SampleBenchmarkRunResponse {
  ok: boolean;
  strategy_key?: string;
  total_cases?: number;
  same_count?: number;
  changed_count?: number;
  cases?: Array<{
    match_id: string;
    turn: number;
    step_index: number;
    matchup: string;
    recorded_action: string;
    recorded_winrate: number | null;
    benchmark_action: string;
    benchmark_winrate: number | null;
    reason: string;
    same_action: boolean;
    changed_from_blunder: boolean;
    latency_ms: number;
  }>;
  error?: string;
}
