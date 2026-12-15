# 校验规则

校验分为几何校验、DXF 检查、机台配置检查、尺寸一致性检查和报告完整性检查。

## 截面型腔与避空前置检查

参数计算阶段必须通过统一的 `validate_section_cavity_geometry` 覆盖全部三种型腔拓扑（矩形槽、`block_to_tile` 一平一弧、`same_r_tile` 上下同 R）：

1. 必须满足 `guide_thickness > relief_size`，以及 `slot_width > center_opening + max(2 * relief_size, 2 * 0.50 + relief_size)`。前者和宽度第一项保留生成器已有必要条件；第二项确保槽顶平面或主弧保留段有正长度，避免侧部外避空与中心固定 R0.50 圆弧相交。`relief_size` 为四处侧部避空的直径（`relief_count` 必须为 `4`），中心固定 R0.50 保持不变。
2. 含主圆弧的拓扑（`block_to_tile`、`same_r_tile`）必须满足 `slot_width < 2 * R_form`，且侧部避空交点与中心 R0.50 外切点保持严格顺序（`center_left_arc_tangent.x > upper_left_intersection.x`、`lower_left_intersection.x < lower_right_intersection.x`），防止生成反向线段或 `>180°` 绕圈主圆弧。
3. 所有拓扑均须检查导轨外框上下边界净空：型腔顶部过渡高度（中心 R0.50 圆心/颈部起点、侧部避空上沿及上弧最高点 `top_y + arc_sagitta`）必须严格小于外框高度 `outer_height`，槽底避空下沿必须严格大于 `0`，防止 `bed_618` 等高槽底机台在厚料或 `triple_double_up_up_up` 大矢高瓦型时型腔顶穿导轨上表面。采用 `fixed_top_gap` 模式的机台（`triple_single_up_up`、`triple_double_up_up_up`）在前置检查、截面重建与侧视投影中统一使用动态槽底 `outer_height - block_fixed_top_gap - guide_thickness`。
4. 所有拓扑均须检查导轨外框横向净空：`guide_slot_width + relief_size < outer_width - 1e-6`（取机台 `section_outer_width` / `block_outer_width` 及模板实测外框宽度）；并在 `section_contour_audit` 中复核 `PARAM_SLOT` 的精确 X 包络严格落在 `FIXED_TEMPLATE` 外框宽度内，禁止槽腔向左右外框凸出。
5. `block_to_bread_rectangular`（`slot_reference == "width"`）必须提供磨前宽度上下公差，且磨前方块长度必须与成品长度一致（误差 `<= 0.01 mm`）。

计算与画图调用同一检查函数；输入不满足时返回中文 HTTP 422（`BlockReliefGeometryError`），说明当前槽宽、开口、避空直径/半径或高度超限值，不启动子进程，不创建图纸任务或正式 DXF。检查通过后仍须执行完整几何和正式图校验。

开口先按 `min(slot_width * 0.30, machine.section_center_opening)` 向下取两位小数，
其中使用机台配置上限；三头机双导轨（上上上）按 2026-11-16 用户要求改为 2.00 mm，其他机台上限不变。例如槽宽 3.03 mm、上限 2.00 mm 时，
实际开口为 0.90 mm；`4-1` 要求槽宽大于 2.90 mm，同时导轨厚度必须大于
1.00 mm。槽宽 2.53 mm 时，实际开口 0.75 mm，`4-1` 要求槽宽大于
2.75 mm，仍须在输入阶段拒绝。不得通过自动减小避空或修改槽宽绕过检查。
直接调用冻结生成器遇到同类参数错误时必须正常返回失败，不得触发
PyInstaller 未处理异常弹窗。不得因尺寸定义点审计通过而忽略圆弧相交。

## 几何校验

1. 相邻图元端点距离误差必须小于 0.001 mm。
2. 闭合轮廓必须严格闭合。
3. forming profile 内外 R 必须相等，且均为 `R_form`。
4. 弦宽实测必须等于对应参数。
5. `guide_thickness_raw = preform_thickness_mid + thickness_clearance_mid`。默认间隙按磨前形状取 `0.12/0.18/0.25 mm`，显式勾选“磨单边/高要求”时取 `0.09 mm`。将原始厚度按十进制 `ROUND_HALF_UP` 取到 `0.01 mm` 得到 `guide_thickness`。截面、侧视、定义点与正式标注均使用此结果。
6. 五段同 R 成型磨前规格若带第五项厚度公差，`preform_thickness_mid` 必须使用厚度上下公差平均值计算。

### 取整与报告

- 磨前方块的固定顶隙机台，CLI 与 JSON 入口均先算最终导轨厚度，再从外框高度扣减固定顶隙和该厚度。例如 `2.175 + 0.12 = 2.295 → 2.30 mm`，槽底为 `27.00 - 3.00 - 2.30 = 21.70 mm`。砂轮目标吃入量继续使用磨前厚度中值。
- `report.json` 的单导轨 `process_parameters.guide_thickness` 与双导轨 `shared_parameters` 均保留 `guide_thickness_raw`、加工精度和取整规则。双导轨的槽宽和厚度算式保留原始中值，发生取整时同时列出原始和最终结果。
- 正式尺寸、文件名型腔参数和前端数值按同一规则取两位小数。后端统一调用 `format_dimension`，前端调用 `formatFixedHalfUp`。仅对距离半分位不超过 `1e-12 mm` 的坐标浮点误差做修正，禁止先取六位小数再取两位。`12.46499996228` 应标为 `12.46`，`R80.005` 应标为 `R80.01`。入丝口仍按规定向下取整。

## 槽宽校验

槽宽输入必须带上下公差，不能再用无公差槽宽沿用历史规则。

```text
preform_width_max = nominal_chord_width + preform_upper_tol
preform_width_min = nominal_chord_width + preform_lower_tol
preform_width_tolerance_range = preform_width_max - preform_width_min
slot_clearance_mid = 0.04 if preform_width_tolerance_range <= 0.02
slot_clearance_mid = 0.05 if preform_width_tolerance_range > 0.02
slot_width_raw = nominal_chord_width + (preform_upper_tol + preform_lower_tol) / 2 + slot_clearance_mid
slot_width = slot_width_raw rounded half-up to 0.01 mm
```

机台最小精度为 0.01 mm。对称度要求特别高可显式覆盖为 `0.03 mm`；大瓦片可显式覆盖为 `0.08 mm`。

## 侧面尺寸校验

```text
side_projected_slot_height = slot_base_height + side_cut_in_allowance
side_clearance_height = guide_outer_height - slot_base_height - guide_thickness - upper_cavity_sagitta + wheel_cut_allowance
```

侧视型腔投影厚度必须独立对照截面真实导轨厚度。禁止使用同一个派生值同时
生成投影和校验投影，否则错误厚度会自洽地通过检查。所有 7 机台（含单导轨全部 `BlockGuideSection` / `TileSection` 工况及双导轨全部视图）均须通过：

1. 截面 `PARAM_SLOT` 实测侧部避空上下高度与侧视 `SIDE_DERIVED` / `SIDE_CAVITY` 实测投影高度一致（误差 `<= 0.001 mm`，含 `block_to_tile` 下弧 `arc_center_side == "lower"` 的 `arc_sagitta` 上平面抬升）；
2. 侧视投影线数量与高度审计不得先按 `expected_y` 预过滤观察集，任何多余或缺失投影线均禁止 release；
3. 单导轨 `_build_triple_single_down_up_flat_arc_dxf_doc` 同样执行 `assert_side_view_consistency`；`double_head_up_down` 在全工艺类型下均须扫除并校验 `(lower_y + 0.5, upper_y - 0.5)` 内残留的 `SIDE_TEMPLATE` 虚线。

默认：

- `side_cut_in_allowance = 0.50`
- `wheel_cut_allowance = 0.20`

## 旧图元残留校验

release 中不得残留旧规格参数化槽口图元。单导轨检查 `_check_old_parametric_geometry_absent` 必须先从实际模型空间 `FIXED_TEMPLATE` 外框定位真实截面工作区坐标（不得硬编码 `(0, 0..27)`）。检查对象包括：

- 固定模板层中位于实际截面工作区的旧槽口圆弧；
- 固定模板层中位于实际截面工作区且非外框/通宽基准线的旧槽口线段；
- 旧规格尺寸文本；
- debug/reference 图层。

## 尺寸一致性校验

关键尺寸：

- `R_form`
- `slot_width`
- `guide_thickness`
- `side_projected_slot_height`
- `side_clearance_height`

每个关键尺寸必须检查：

- 显示文字；
- DIMENSION 定义点或 `actual_measurement`；
- 几何实测值。

三者误差不得超过 0.001 mm。带公差槽宽必须先按标准文件公式计算原始值，再按 0.01 mm 机台精度输出，例如 `4.50(-0.02/-0.05)` 输出 `4.52±0.01`。

`R_form` 原生半径标注数量必须由最终成型磨前型腔拓扑决定，而不是由机台或成品 R 数量决定：矩形槽每节为 `0`，一平一弧每节为 `1`，上下同 R 型腔每节为 `2`（含 `triple_single_down_up` 的 `same_r_tile` 输出 `2` 个 `R_form`；双导轨两节合计分别为 `0`、`2`、`4`，`triple_double_down_up_up` 与 `triple_double_up_up_up` 均严格强制）。每个 `R_form` 标注的定义点必须绑定对应的真实保留主圆弧，且其渲染 `*D` 标注块的引出线/箭头必须与 `defpoint4` 同步一致；砂轮圆弧与砂轮半径标注统一按图层（`SIDE_TEMPLATE` / `SIDE_DIMENSION`）、视图区域及 `CAD_DIM_ROLE` XDATA（`wheel_radius` vs `section_r_form`）识别，禁止依赖 `R == wheel_radius` 区分，使 `R_form == wheel_radius` 在全部 7 机台上稳定通过。主圆弧短弧扫角审计（`0° < sweep < 180°`）同时覆盖单导轨与双导轨的 `block_to_tile` 和 `same_r_tile`。模板 `DIMENSION` 只可复用样式和文字布局；复制前必须移除旧 `DIMASSOC` 关联，再以最终几何重新建立定义点，禁止继承模板历史关联。

槽宽与导轨厚度的圆角虚拟基准审计（`_rounded_slot_virtual_datum_is_valid`）仅在定义点未直接落于实体几何时生效，且必须校验定义点位于当前节 `PARAM_SLOT` 避空包络内（槽宽对应左右槽壁，导轨厚度须位于槽壁包络内且虚拟角点与避空圆心重合），禁止槽壁外的悬空定义点通过审计。

截面尺寸角色（外框宽高、槽宽、导轨厚度、中心开口、槽底高度、顶部间隙、4-避空直径、2-R0.5、`R_form`）由模板尺寸自身几何族识别并写入 XDATA `CAD_DIM_ROLE`，再由 `src/section_dimension_spec.py` 按当前 `SlotDimensionGeometry` 重新发射。审计以该角色为准；未分类尺寸、未占用载体或拓扑已不存在的角色（如矩形槽的旧 R）都会使 release 失败。审计报告仍沿用历史标签：`slot_base_height` 在等于机台固定槽底高度时记为 `fixed_slot_base_12`，避空半径/直径记为 `relief`。

## 双规格自检

显式双规格输入的 `report.json` 必须包含 `dual_spec_validation`，且以下
检查全部通过后才允许晋级 release：

1. 磨前规格与成品规格独立存在；
2. 槽宽名义值和上下公差来自磨前规格；
3. 导轨基础厚度来自磨前厚度中值；
4. 需要导轨主 R 时该 R 来自成品规格；单 R 矩形槽仍须在报告中保留成品目标 R；
5. 单 R 面包型成品且磨前为方块时，导轨生成矩形槽，不得把成品 R 写入导轨截面；
6. 双 R 成品且磨前为方块时，导轨 R 面必须与第一砂轮同侧，圆心和平面在对侧；
7. 双 R 保持瓦型分类，不被标为面包型；
8. 弧面圆心侧与第一砂轮侧相反；
9. 模板旋转/镜像后的方向向量仍互为反向；
10. 成品宽度不得覆盖磨前宽度；
11. 不得存在未解决 warning。

模板直径标注必须按直径两端点和真实圆心审计。`4-∅1.00` 的几何半径
为 0.50 mm；不得把直径 DIMENSION 的一个端点误当圆心。

方块磨前矩形槽的截面下沿高度标注，必须按其外框底边到槽底的几何关系识别，
不得只按模板文字 `18` 查找；模板中的尺寸文字允许为空。槽宽或槽底高度变化后，
型腔内的旧定义点必须重绑到当前槽底与侧部避空的真实切点，另一端绑定外框底角；
既有外框投影式标注保留外框竖边上的基准 X，并更新槽底高度 Y。
必须重新渲染标注块，使引出线、显示值、定义点和实测高度一致。上部间距标注同样
必须跟随当前槽顶更新，不得沿用历史 `6.85` 等尺寸的旧取点。

`triple_double_down_up_up` 还必须审计 release 中全部 DIMENSION 的定义点，并输出 `dimension_definition_point_audit.json`。每项必须包含 `dimension_role`、`measurement`、`display_text`、`defpoint2`、`defpoint3`、两个预期几何点、`point_error` 和 `bound_to_geometry`；`point_error > 0.01 mm` 时禁止 release。

模板中的小尺寸（导轨厚度、固定台阶）不得按“距新槽边固定 5 mm”识别。槽宽变化后该阈值会改变命中对象，未被选中的旧厚度尺寸会残留在 release 中（例如遗留 `2.10`）。识别顺序固定为：上端点落在当前槽顶、尺寸 X 位于当前槽宽内、距槽中心最近；不得以槽宽相关的距离作为首条件。

所有 `DIMENSION` 的显示文字必须与原生 `group 42` 测量值一致（容差 `0.01 mm`）。文字允许带 `4-` 数量前缀、`R`/`∅`/`%%c` 符号和公差后缀；解析后的绝对值与测量值不一致时禁止 release。该检查用于捕获旋转标注定义点正确、但原生测量值与显示值不符的情况。

重建后的槽型参数区内不得存在未绑定角色的线性尺寸。参数区按同节 `slot_width` 尺寸的 X 跨度和 `guide_thickness` 尺寸的 Y 区间确定；落入该区域且角色仍为 `other_release_dimension` 的尺寸视为旧模板残留，禁止 release。机台外框、固定台阶和跨槽总尺寸不在参数区内，不受此规则影响。

所有尺寸文字之间必须保留至少 `1.2 mm` 的净间隙。保存 DXF 前统一执行布局：线性尺寸沿其尺寸线法向平移 `group 10`，`defpoint2`/`defpoint3` 保持绑定实测几何，测量值不变；半径/直径尺寸仅在碰撞不可避免时平移文字，并同步更新标注块引出线自由端与箭头方向，保持 `defpoint`/`defpoint4` 绑定实测圆弧不变。单次位移不超过 `24 mm`，仍无法消除碰撞时保留原布局并由 `dimension_text_overlaps` 禁止 release。双导轨全部精度、侧视、重复图元及轮廓审计均必须在最终布局完成后执行。布局结果和剩余碰撞写入尺寸审计 JSON。

操作员通过 `dimension_offsets` 提交的自定义标注偏移（`apply_custom_dimension_offsets`）在 `resolve_dimension_text_overlaps` 之后、所有最终正式审计（`inspect_release_doc`、`dimension_definition_point_audit`、`find_dimension_text_overlaps`、`dimension_precision_audit`）之前应用，使人工微调优先于自动布局且不绕过任何 release 门禁。每项偏移按稳定 `dim_key` 匹配（大半径 `R_form` 与 `wheel_radius` 仅按圆心与半径编码，不依赖随拖动角度变化的 `defpoint4`，保证跨角度拖动与 Step 2↔Step 3 `dim_key` 100% 不变），单轴位移钳位在 `[-60.0, 60.0]` mm 内（忽略 `< 1e-4` mm）：线性尺寸优先原地几何平移既有 `*D` 标注块（保持原始箭头、尺寸界线间隙/超出量、字体字高与颜色，仅当 `*D` 块缺失/为空时回退 `dimension.render()`），法向位移拉伸/缩短两条尺寸界线并同步平移尺寸线、箭头与文字；仅当存在平行向位移（`|para_delta| >= 1e-4` mm）时才置 `dimtype |= 128`、沿尺寸线滑动文字并同步引出尾线，纯法向拖动禁止产生多余尾线；大半径 `R_form` 与 `wheel_radius`（`radial_style == "aligned_arc_extension"`）按 GB/T 4458.4 + ISO 129-1 对齐凹侧半径规范重建 `*D` 标注块（`dimtype = 164`、`dimstyle = "TH_GBDIM"`、`dimtih = 0`、`dimtoh = 0`、`dimtad = 1`、`dimupt = 1`、`dimcen = 0`），同步写入 AutoCAD 原生 `ACAD_DSTYLE_DIMRADIAL_EXTENSION` XDATA（`387=1, 388=phys_start_rad, 390=phys_end_rad`），将目标点投影至同心圆角度（并钳位在视图附着包络内），保持圆心与半径严格锁定，在凹侧生成唯一一条起于箭头底端的截短直径向 `LINE`（严禁折线水平基准台或穿心全长线）、指向外侧 `defpoint4` 的实心三角形 `SOLID` 箭头、旋转在 `(-90°, +90°]` 且居中对齐的 `MTEXT`，以及当 `defpoint4` 位于物理圆弧跨度之外时从较近物理端点延伸至 `defpoint4` 外加 `dimexe / R` 超出量的同心延伸 `ARC`；小避空半径/直径标注（`4-∅1.00`、`2-R0.50`、`4-R0.50`，`radial_style == "dogleg"`）继续沿用 GB/T 4458.4 折线引出规范并保持 `defpoint`/`defpoint4` 100% 锁定。首次自定义偏移时通过 `CAD_DIM_BASE_TEXT` XDATA 持久化未偏移基准文字中心，确保二次拖动始终以原始基准加总偏移计算、无跳变与棘轮漂移。若偏移后产生文字重叠（`< 1.2 mm`）或任一审计失败，仍禁止输出正式图纸并在任务重导接口中保持原正式文件不被改动。`drawing_scene` 同步在 `dim_axis == "radial"` 标注图元上暴露只读几何元数据（`is_diameter`、`radial_style`、`radial_center`、`radial_target`、`radial_opposite`、`radius`、`arc_span`、`base_text_position`、`text_height`，缺省键省略不输出 `null`）以支持前端 1:1 实时对齐/折线预览。

跨机台矩阵审计由 `scripts/dimension_matrix_audit.py` 固定执行：7 机台 × 3 条工艺路径 × 7 档槽宽 × 3 档厚度，双导轨必须复用 `DualGuideTemplateEngine`。`bed_618` 在厚度 `6.55 mm` 时机台 27 mm 截面高度不足以容纳 `20.9 mm` 槽底加导轨厚度，整组记录为已知不可制造组合，不视为回归失败。

弧面槽底的机台固定型腔下沿（例如 `12.0 mm`）是到名义弦线的基准，不是弧面上的实体点。审计允许一个端点绑定真实几何、另一端点位于名义弦线，且该虚拟端点偏离弧面的距离不超过当前槽宽对应的弓高；其他尺寸仍须两端绑定真实几何。大半径标注（`R_form`、`wheel_radius`）默认在物理保留主弧段上或经同心延伸圆弧引至空白导轨体内标注；`dimension_definition_point_audit`（`src/dual_guide_release_audit.py::_nearest_radius_geometry`）仅当同时满足以下两项严格条件时才接受同心延伸圆弧绑定（`binding_mode = "concentric_arc_extension"`）：（1）圆心 `defpoint` 与真实物理圆弧圆心误差 `<= 0.01 mm` 且 `|dist(defpoint4, center) - R| <= 0.01 mm`；（2）`*D` 标注块内存在与真实物理圆弧同心同半径（圆心与半径误差均 `<= 0.01 mm`）的 `ARC`，其角跨度以 `<= 0.02 mm` 弧长误差连接物理圆弧某一端点与 `defpoint4` 角度（允许在 `defpoint4` 外侧保留 `dimexe` 超出量）。若 `defpoint4` 脱离圆周或 `*D` 块缺少有效同心延伸圆弧，审计必须判定失败并禁止 release。

双导轨机型的 `release_allowed = true` 必须同时满足：共享 DXF 实体审计（`doc.audit()`）、正式图图层白名单（禁止调试/异常图层）、无公式文字残留、两节截面无旧规格参数化图元残留、11 项 `dual_spec_validation`、截面与侧视型腔高度一致、显式输入规则正确、机台外轮廓为白色 Continuous、型腔投影线为绿色 DASHED、全部尺寸定义点绑定真实几何、无未规范产品参考厚度或未绑定 `1.80` 残留尺寸、上下砂轮缺口安全规则通过、双导轨两节参数同步；且无论校验成功或失败都必须先写入 `report.json` 再阻断/删除正式图。双导轨 `_handle_product_reference_dimensions` 与 `_find_dual_slot_base_dimension` 不得误删已分配正式角色或受保护的截面尺寸（如 `preform_thickness_mid == center_opening` 时的 `section_center_opening` 或 `slot_base == 2.00` 时的 `guide_thickness`）。

所有机台及所有磨前形状的砂轮目标吃入量均为 `preform_thickness_mid * 0.6`。若由此得到的 R80 自然开口大于 `product_length * 0.6`，校验必须确认生成器通过移动圆心限制开口，并使报告值、圆心、圆弧端点和相关 DIMENSION 定义点一致；机台配置不得用固定吃入量覆盖该公共规则。

release 必须按最终 DXF 实体审计截面型腔：`PARAM_SLOT` 每一节只能形成一条连续腔体链，链内相邻端点误差不得大于 `0.001 mm`，两个腔口端点必须各自与重建后的 `FIXED_TEMPLATE` 顶边精确相接，且顶边不得跨过腔口。任一断点、分叉、重复桥接或节数不符都必须禁止 release。

截面型腔 `PARAM_SLOT` 的有效颜色必须为白色 `7`；截面中心线 `SECTION_CENTER` 必须为红色 `1`、线型 `CENTER`。样式审计失败时不得输出正式图。

侧视投影必须校验“磨前方块 `2` 条、磨前面包型 `3` 条、磨前瓦型 `4` 条”，不得使用成品形状决定线数。618 和双头机（上下）还必须校验对应型腔投影线在实际砂轮开口内断开；合法的弧端线与弧顶线不得作为重影删除。双导轨机型必须拒绝端点完全相同的重复 `SIDE_CAVITY` 实体，并分别审计 R80 半径标注的目标点、吃入量和关键高度标注的弧顶定义点及同 X 基准点。

所有 `block_to_tile` release 还必须审计截面避空拓扑：每一节导轨均应有
`4-1 + 2-R0.50` 六处避空圆弧；中心两处圆心 X 坐标只由中心开口和固定
R0.50 决定，不得随槽宽外移；主 R 的实际圆心必须位于 `arc_side` 的对侧，
并与对应的中心/侧部避空切点连续。该审计覆盖全部单导轨和双导轨机台，
防止上 R 的瓦型截面误走面包型构造分支。

四处 `4-*` 侧部避空另须通过外弧段审计：每段扫角大于 `180°`，左侧弧的
中点 X 必须在左槽边外、右侧弧的中点 X 必须在右槽边外。任一短内弧、扫角
反向或只有部分避空被修正时，禁止 release。双导轨的两节必须分别通过。

所有机台 release 均必须执行：参数图元重复审计（含 `FIXED_TEMPLATE` 与 `SIDE_TEMPLATE` 跨层精确重复图元检测）、完整 DIMENSION 定义点审计、`*D` 标注块箭头与尺寸界线几何完整性审计（`src/dimension_arrow_audit.py::build_dimension_arrow_audit`）、关键尺寸角色审计、侧视砂轮圆弧与外轮廓端点连通性审计（误差 `<= 0.001 mm`，按任务输入砂轮半径而非硬编码 `R80`）、上下砂轮缺口安全审计（含 `BlockGuideSection` 与 `TileSection`）和两位小数显示审计。单导轨与双导轨的失败原因均通过 `src/validation_report.py::build_audit_summary` 与 `validation_failure_message` 输出统一中文诊断。任一失败不得晋级正式 `release.dxf`。砂轮半径审计使用任务输入值，默认 `R80`。

## `*D` 标注块箭头与尺寸界线完整性门禁

所有机台在单导轨（`src/inspection.py`、`src/validator.py`）、双导轨（`src/dual_guide_engine.py`）与统一定义点审计（`src/dual_guide_release_audit.py`）中均须执行 `dimension_arrow_audit`，并将结果写入 `report.json` 与 `dimension_definition_point_audit.json`：

1. **禁止 `*D` 顶点扭曲与非规范线性渲染**：线性标注更新参数后必须先按 `(defpoint3 - defpoint2) · (cos(angle), sin(angle)) >= 0` 规范化定义点顺序，再经 `render_linear_dimension` / `rebuild_linear_dimension_block` 完整重建 `*D` 块（保留模板文字样式、公差堆叠与外侧引出尾线；`top_gap` 按标注线所在侧绑定近侧槽顶/外框顶）；半径/直径标注必须按有效 `dimasz` 完整重建箭头与引线，严禁残留旧模板浮空箭头。
2. **线性 `DIMENSION` 检查**：`*D` 块非空且无零长度线段（`<= 1e-6 mm`）；恰有 `2` 个箭头（`SOLID` 或 `INSERT`），尖端与 `defpoint2`/`defpoint3` 在尺寸线上的投影重合（误差 `<= 0.02 mm`）；两箭头长度差 `<= 0.05 mm` 且均在 `[0.65, 1.35] * dimasz` 内，长宽比在 `[1.8, 4.8]` 内；两箭头严格共轴反向（点积 `< -0.95`）；窄跨度不得出现向内挤压碰撞，宽跨度不得出现反向外置箭头；当定义点偏离尺寸线超过 `0.5 mm` 且未抑制尺寸界线时，必须存在对应尺寸界线。
3. **半径 / 直径 `DIMENSION` 检查**：至少存在 `1` 个有效箭头，长度在 `[0.65, 1.35] * dimasz`、长宽比在 `[1.8, 4.8]`；半径标注所有箭头尖端均须落在 `defpoint4` `0.05 mm` 内；双箭头直径标注须同时锚定 `defpoint` 与 `defpoint4` 且不得存在脱离圆周的浮空箭头。
4. 交互式拖动偏移（`apply_custom_dimension_offsets`）之后的正式候选 DXF 同样受本门禁约束，任一异常即禁止晋级 `release.dxf`。

## report.json

`report.json` 中的 `release_allowed` 只有在所有检查通过时才允许为 `true`。正式 `release.dxf` 只能在 `release_allowed = true` 后生成。
## 三头机下上方块磨瓦尺寸链

`triple_single_down_up` 的瓦型/馒头型参数化 release 必须包含以下带持久化角色标识的参数化 `DIMENSION`：

- `section_center_opening`
- `lower_wheel_notch_opening`
- `lower_wheel_key_process_height`
- `upper_wheel_key_process_height`
- `upper_wheel_local_cut_in_depth`

每个角色必须且只能出现一次，并同时满足：

1. `DIMENSION.get_measurement()` 与最终几何计算值误差不大于 `0.001 mm`。
2. 显示文字与当前参数格式化结果一致。
3. 定义点绑定最终槽口、外框或安全调整后的 R80 圆弧几何。
4. report 中输出 `expected_value`、`actual_dimension_measurement`、`display_text`、`definition_points`、`bound_to_geometry` 和 `status`。

任一角色缺失、重复、测量不一致或未绑定几何时，禁止 release。三头机单导轨（下上）截面顶部开口按 30% 比例计算、上限为 `2.0 mm`；标注必须与当前实际开口一致，若仍存在旧 `4.0 mm` 上口尺寸，同样禁止 release。

## 双导轨砂轮真实切入校验

两节局部视图及总装视图的每个砂轮按位置角色独立检查，不能只验证尺寸是否
绑定某段圆弧。`wheel_notch_geometry_audit` 必须记录当前型腔基准、目标与实测
吃入量、目标与实测缺口宽度、产品长度限制及外轮廓连接情况。下上上机型
上砂轮基准取当前最高型腔投影线；上砂轮关键高度由外框顶部至实际弧顶重算，
不得固定为模板的 12.70 mm。每个砂轮的深度、开口误差与外轮廓端点间距均
不得大于 0.001 mm；任一缺失、未切到型腔或超过限制时，禁止输出正式图纸。

成型磨前方块厚度仍作为导轨厚度和砂轮吃进量计算参数，但不在 release 图纸中单独标注。

## 上砂轮真实投影开口门禁

所有 7 种机台的上轮限宽以真实型腔最高投影层为基准，瓦型包含上弧顶矢高。
`cavity_projection.audit_wheel_projection_openings` 从最终 DXF 圆弧与每个投影高度
求真实交点，输出 `projection_levels`、逐层 `opening` 和 `within_limit`。
单导轨 `upper_wheel_notch_safety.projection_opening_audits` 与双导轨
`wheel_notch_geometry_audit.wheels[*].projection_opening_audit` 必须全部通过；
缺失砂轮、最高层无真实交点、最高层开口与报告不一致，或任一层开口超过
`product_length * 0.6` 均禁止 release。非控制内侧层无交点时记录 null，不视为缺陷。

跨机台回归覆盖 7 机台 × 3 磨前/成品路径 × 2 组长度及砂轮半径，并逐机注入
“只按上弧端点限宽”的旧缺陷，确认弧顶超限能被门禁拒绝。
