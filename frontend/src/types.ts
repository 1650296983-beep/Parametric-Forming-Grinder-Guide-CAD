export type Shape = "tile" | "bread";
export type PreformShape = "block" | "same_r_tile";
export type FinishedShape = "tile_shape" | "bread_shape";
export type PreGrindingShape = "rectangular_block" | "same_r_tile";
export type ProductShape = FinishedShape | PreGrindingShape;

export interface Machine {
  id: string;
  name: string;
  guide_type: "single_guide" | "double_guide";
  guide_length: number;
  guide_sections: number;
  wheel_positions: string[];
  section_outer_width: number;
  section_center_opening: number;
  section_center_opening_ratio: number;
  section_center_opening_max: number;
  section_slot_base_height: number;
  template_coordinate_system: string;
  supported_by_web_generation: boolean;
  wheel_radius: number;
}

export interface DesignInput {
  machine_type: string;
  guide_rail_type: string;
  wheel_sequence: string[];
  first_wheel_side: string;
  template_coordinate_system: string;
  finished_spec: string;
  pre_grinding_spec: string;
  product_shape_after: FinishedShape;
  product_shape_before: PreGrindingShape;
  /**
   * Compatibility-only metadata. The Web form intentionally does not send it:
   * the tolerances embedded in pre_grinding_spec are the single source of truth.
   */
  tolerance?: Record<string, number | null>;
  relief: string;
  single_side_or_high_requirement: boolean;
  high_symmetry_requirement: boolean;
  large_tile_clearance: boolean;
  wheel_radius: number;
  dimension_offsets?: DimensionOffsetOverride[];
}

export type DimensionAxis = "x" | "y" | "radial";

export type RadialDimensionStyle = "aligned_arc_extension" | "dogleg";

export interface RadialArcSpan {
  start_angle_deg: number;
  end_angle_deg: number;
}

export interface RadialLayout {
  origin: DrawingPoint2D;
  arrow_length: number;
  dim_gap: number;
  dim_exe: number;
}

export interface DimensionTextBounds {
  min_x: number;
  min_y: number;
  max_x: number;
  max_y: number;
}

export interface DimensionOffsetOverride {
  dim_key: string;
  handle?: string | null;
  role?: string | null;
  dx: number;
  dy: number;
}

export type DimensionLayoutFileEntry = GeneratedFile | string | null;

export interface DimensionLayoutUpdateResponse {
  ok: boolean;
  release_allowed: boolean;
  task_id: string;
  scene: DrawingScene;
  files: Record<string, DimensionLayoutFileEntry>;
  report?: Record<string, unknown>;
  audit_summary?: AuditSummary | null;
  dwg_export?: DwgExportStatus | null;
  storage_compacted?: boolean;
  dimension_offsets?: DimensionOffsetOverride[];
}

export interface DerivedParameters {
  slot_width: number;
  slot_width_tolerance: number;
  slot_width_raw: number;
  guide_thickness: number;
  thickness_clearance_mid: number;
  center_opening: number;
  relief_label: string;
  relief_count?: number;
  outer_width: number;
  outer_height: number;
  opening_max: number;
  relief_diameter: number;
  relief_radius: number;
  center_transition_radius: number;
  center_transition_count: number;
}

export interface ValidationResult {
  scene: DrawingScene | null;
  parsed?: Record<string, Record<string, unknown>>;
  machine: Machine;
  decision: {
    groove_profile: string;
    final_section_profile_type: string;
    guide_profile_source: string;
    R_form_source: string;
    arc_radius: number | null;
    arc_side: string | null;
    flat_side: string | null;
    warnings: string[];
    process_options: {
      single_side_or_high_requirement: boolean;
      high_symmetry_requirement: boolean;
      large_tile_clearance: boolean;
      wheel_radius: number;
    };
  };
  derived: DerivedParameters;
  message: string;
}

export interface GeneratedFile {
  label: string;
  name: string;
  url: string;
  task_id?: string;
  relative_path?: string;
  can_open?: boolean;
}

export interface AuditSummary {
  release_allowed: boolean;
  contour_closed?: boolean | null;
  layers_clean?: boolean | null;
  dimensions_bound?: boolean | null;
  dimension_total?: number | null;
  dimension_failed?: number | null;
  max_point_error_mm?: number | null;
  failure_reasons?: string[];
}

export interface DwgExportStatus {
  format?: string;
  dwg_version?: string;
  generated: boolean;
  converter_available: boolean;
  error: string | null;
  source_modelspace_entity_count?: number;
  dwg_modelspace_entity_count?: number;
  modelspace_entity_count_matches?: boolean;
  release_dxf_version?: string;
  conversion_dxf_version?: string;
  release_modelspace_entity_count?: number;
  legacy_dxf_compatibility_mode?: boolean;
  expanded_proxy_graphic_entity_count?: number;
  autocad_version?: string | null;
  core_console_path?: string | null;
}

export interface UserSession {
  username: string;
  role: "administrator";
}

export interface EngineStatus {
  running: boolean;
  apiBaseUrl: string | null;
  error: string | null;
}

export interface AutoCadInstallation {
  path: string;
  version: string | null;
  source: string;
}

export type StorageMode = "compact" | "full";

export interface StorageStats {
  storage_mode: StorageMode;
  task_count: number;
  total_bytes: number;
  dxf_bytes: number;
  dwg_bytes: number;
  other_bytes: number;
  reclaimable_bytes: number;
  reclaimable_file_count: number;
}

export interface StorageCleanupResult {
  tasks_scanned: number;
  tasks_compacted: number;
  files_removed: number;
  bytes_freed: number;
  storage_stats: StorageStats;
}

export interface DesktopSettingsUpdate {
  autocad_core_console?: string | null;
  storage_mode?: StorageMode;
}

export interface DesktopSettings {
  autocad_core_console: string | null;
  app_data_root: string;
  storage_mode: StorageMode;
  storage_stats: StorageStats;
  autocad: {
    available: boolean;
    path: string | null;
    version: string | null;
    source: string | null;
    detected: AutoCadInstallation[];
  };
}

export interface GenerationResult {
  task_id: string;
  ok: boolean;
  stderr: string;
  release_allowed?: boolean;
  storage_compacted?: boolean;
  preview?: GeneratedFile | null;
  files?: Record<string, GeneratedFile>;
  audit_summary?: AuditSummary | null;
  dwg_export?: DwgExportStatus | null;
  dimension_offsets?: DimensionOffsetOverride[];
}

export interface CancelTaskResult {
  task_id: string;
  status: string;
  cancelled?: boolean;
  message?: string;
}

export type TaskStatus = "running" | "passed" | "failed";

export interface TaskDerivedSummary {
  slot_width: number | null;
  guide_thickness: number | null;
  groove_profile: string | null;
}

export interface TaskSummary {
  task_id: string;
  task_name: string;
  created_at: string;
  updated_at: string;
  created_by: string | null;
  can_delete: boolean;
  status: TaskStatus;
  error: string | null;
  machine_id: string;
  machine_name: string;
  finished_spec: string;
  pre_grinding_spec: string;
  finished_shape: DesignInput["product_shape_after"];
  pre_grinding_shape: DesignInput["product_shape_before"];
  release_allowed: boolean;
  storage_compacted?: boolean;
  derived: TaskDerivedSummary;
  preview?: GeneratedFile | null;
  files: Record<string, GeneratedFile>;
}

export interface BulkDeleteResult {
  deleted: string[];
  skipped: Array<{ task_id: string; reason: string }>;
}

export interface TaskMetrics {
  total: number;
  today: number;
  passed: number;
  failed: number;
  running: number;
}

export interface TaskHistoryResult {
  items: TaskSummary[];
  metrics: TaskMetrics;
  retention_days: number;
}

export interface TaskDetail extends TaskSummary {
  input: DesignInput;
  audit: {
    release_allowed: boolean;
    inspection_passed: boolean;
    dimension_points_passed: boolean;
    workflow: string[];
  };
  audit_summary?: AuditSummary | null;
  dwg_export?: DwgExportStatus | null;
  scene?: DrawingScene | null;
}

export interface DrawingPoint2D {
  x: number;
  y: number;
}

export type DrawingPrimitiveGroup =
  | "outline"
  | "cavity"
  | "dimensions"
  | "center";

export interface DrawingPrimitiveMeta {
  layer?: string;
  entity_type?: string;
  handle?: string;
  dim_handle?: string;
  dim_key?: string;
  dim_axis?: DimensionAxis;
  text_bounds?: DimensionTextBounds;
  role?: string | null;
  measurement?: number | null;
  display_text?: string | null;
  defpoints?: DrawingPoint2D[];
  audit_ok?: boolean | null;
  point_error?: number | null;
  radius?: number | null;
  center?: DrawingPoint2D | null;
  cx?: number | null;
  cy?: number | null;
  is_diameter?: boolean;
  radial_center?: DrawingPoint2D;
  radial_target?: DrawingPoint2D;
  radial_opposite?: DrawingPoint2D;
  radial_style?: RadialDimensionStyle;
  radial_layout?: RadialLayout;
  arc_span?: RadialArcSpan | null;
  base_text_position?: [number, number] | null;
  text_height?: number;
}

export interface DrawingScene {
  source: "parametric_preview" | "debug_dxf" | "release_dxf";
  units: "mm";
  coordinate_system: "svg_y_down";
  views: DrawingView[];
}

export interface DrawingView {
  id: string;
  label: string;
  bounds: [number, number, number, number];
  primitives: DrawingPrimitive[];
}

export type DrawingPrimitive = {
  id: string;
  group: DrawingPrimitiveGroup;
  color: string;
  dash?: boolean;
} & DrawingPrimitiveMeta &
  (
    | { kind: "polyline"; points: [number, number][] }
    | {
        kind: "text";
        position: [number, number];
        text: string;
        height: number;
        rotation?: number;
        anchor?: "start" | "middle" | "end";
        baseline?: "alphabetic" | "central" | "hanging";
      }
  );

export type GenerationStage =
  | "queued"
  | "preparing"
  | "outline"
  | "cavity"
  | "dimensions"
  | "candidate"
  | "preview"
  | "validation"
  | "promotion"
  | "dwg_export"
  | "complete";

export interface ProgressEvent {
  stage: GenerationStage;
  status: "running" | "completed" | "failed";
  at: string;
  message: string;
}

export interface GenerationProgress {
  task_id: string;
  status: "running" | "passed" | "failed";
  stage: GenerationStage;
  events: ProgressEvent[];
  message: string;
  error: string | null;
  scene: DrawingScene | null;
  result: GenerationResult | null;
}
