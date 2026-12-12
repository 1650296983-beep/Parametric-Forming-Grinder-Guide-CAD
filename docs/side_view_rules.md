# 侧面投影规则

侧面投影图与截面图一起输出在 DXF 和 PNG 预览中。侧面固定结构来自机台 `side_template.dxf` 和 `config.yaml`，派生尺寸来自当前产品导轨参数。

## 固定模板

固定模板尺寸由机台配置控制：

- `guide_length`
- `side_fixed_spans`
- `wheel_positions`
- `guide_sections`
- `layout`

对于双头机 435 mm 模板，固定分段为：

```text
90 + 200 + 145 = 435
```

对于三头机单导轨（上上）379 mm 模板，固定分段为：

```text
99 + 180 + 100 = 379
```

三头机单导轨（下上）379 mm 模板同样使用：

```text
99 + 180 + 100 = 379
```

砂轮位置为 `["下", "上"]`，侧面模板必须保留下砂轮、上砂轮各一个 R80 缺口。

三头机单导轨（下上）的侧面投影不得套用普通瓦型的 `slot_base_height + 0.50` 规则：

```text
slot_base_height = 12.0  # 截面型腔下沿固定值
slot_top_height = slot_base_height + guide_thickness
preform_block_thickness_mid = preform_thickness + (upper_tol + lower_tol) / 2
lower_requested_cut_in_depth = preform_thickness_mid * 0.6
upper_requested_cut_in_depth = preform_thickness_mid * 0.6
natural_opening = 2 * sqrt(80^2 - (80 - requested_cut_in_depth)^2)
opening_limit = product_length * 0.6
lower_cavity_notch_opening = min(natural_opening, opening_limit)
upper_cavity_notch_opening = min(upper_natural_opening, opening_limit)
effective_lower_cut_in_depth = 80 - sqrt(80^2 - (lower_cavity_notch_opening / 2)^2)
effective_upper_cut_in_depth = 80 - sqrt(80^2 - (upper_cavity_notch_opening / 2)^2)
effective_notch_top_height = slot_base_height + effective_lower_cut_in_depth
```

下砂轮 R80 圆心：

```text
center_y = lower_y + effective_notch_top_height - 80
```

上砂轮 R80 圆心：

```text
upper_cavity_datum_y = base_y + max(cavity_projection_offsets)
center_y = upper_cavity_datum_y - effective_upper_cut_in_depth + wheel_radius
```

上砂轮圆弧必须与导轨上表面和型腔槽顶投影线真实相交，槽顶投影线断口端点必须落在 R80 弧上。上下两处 R80 半径标注的圆心定义点和箭头目标点必须跟随重算后的圆弧。

“缺口开口”必须分别对下、上砂轮计算。每一侧统一按 `preform_thickness_mid * 0.6` 求 R80 自然开口；若开口超过 `product_length * 0.6`，则移动对应 R80 圆心并重算有效吃入量。因而 `lower_cavity_notch_opening` 与 `upper_cavity_notch_opening` 均不得大于产品长度的 `60%`。该约束适用于所有机台、所有含对应砂轮的位置，不能只覆盖下砂轮，机台配置也不得覆盖该比例。

release 校验必须从 DXF 几何实体直接测量上下 R80 的最终开口，并要求每个实测值不大于 `product_length * 0.6`、与报告值误差小于 `0.01 mm`。

砂轮半径为任务级参数，默认 `R80`。修改半径时必须按机台砂轮位置角色更新圆弧、连接轮廓、投影断口、吃入尺寸和半径标注；禁止以“半径等于 80”作为砂轮身份判断条件。

每条侧视型腔投影线必须与最终砂轮圆弧求真实交点；只有实际相交的线才断开，不得用同一个预估开口强制裁剪全部投影层。

所有机台上砂轮的开口限制基准必须取真实型腔投影的最高层，包括同 R 瓦型的上弧顶，以及 `block_to_tile` 下弧圆心在下侧（`arc_side == "lower"` 且 `arc_center_side == "lower"`，即 `R_inner - R_outer > 10.00 mm`）时因下弧矢高抬升的平顶高度（`offsets = (0.0, guide_thickness + arc_sagitta)`）。
`upper_cavity_sagitta = max(cavity_projection_offsets) - guide_thickness`；普通磨前方块为零，
下弧圆心在下侧的 `block_to_tile` 为下弧矢高 `arc_sagitta`，磨前瓦型为上弧矢高，不能只按上弧端点高度限制开口。三头双导轨上上上（`triple_double_up_up_up`）在全部工况（含 `same_r_tile`）均统一以 `slot_base_height = outer_height - block_fixed_top_gap - guide_thickness` 定位截面与三处侧视图，砂轮圆心加上当前 `upper_cavity_sagitta` 重算，确保截面与侧视零错位；下上上两节和总装继续使用相同公共基准。上轮关键高度、局部吃入量和所有相关 DIMENSION 定义点均须同步更新。

release 必须逐条实测全部真实型腔投影上的圆弧开口，并在报告中保留逐层结果。
没有真实交点的内侧投影层记为 `opening = null`（无缺口），允许保留完整投影线；
最高控制层必须真实相交，实测开口须与当前计算值一致，且任一相交层超过
`product_length * 0.6` 都禁止正式晋级，不能仅检查端点层或报告中的预估值。


对于 618 磨床 300 mm 模板，固定分段为：

```text
170 + 130 = 300
```

618 砂轮位置为 `["上"]`，侧面模板必须保留一个上砂轮 `R80` 缺口，并保留面端 `R15` 上料缺口。618 的导轨型腔下沿高度为固定 `20.9`，侧面投影中该内部槽线必须放在 `SIDE_DERIVED` 层；槽顶线按当前导轨厚度派生：

```text
side_projected_slot_height = 20.9
side_slot_top_height = 20.9 + guide_thickness
side_clearance_height = guide_outer_height - 20.9 - guide_thickness - upper_cavity_sagitta + wheel_cut_allowance
```

618 不套用普通瓦型的 `slot_base_height + 0.50` 作为型腔下沿投影高度。

既有单导轨模板继续按各自规则使用 `SIDE_DERIVED`，型腔投影线统一继承绿色 `3` 和 `DASHED`。双导轨机型的机台外轮廓放在 `SIDE_TEMPLATE`，颜色 `7`、线型 `Continuous`；型腔投影线放在 `SIDE_CAVITY`，颜色 `3`、线型 `DASHED`；中心线使用 `SIDE_CENTER`。隐藏辅助线或 debug 线单独放在 `SIDE_DEBUG` 层并使用 `DASHED`。

侧视型腔投影线数量只由成型磨前形状决定，与成品形状无关：磨前方块为上下两个平面，共 `2` 条；磨前面包型为一个平面和一个弧面，共 `3` 条；磨前瓦型为上下两个弧面，共 `4` 条。每个弧面分别投影弧端基准和真实弧顶，弧顶偏移必须由磨前 R 与弦宽计算，禁止沿用模板历史偏移。

## 派生尺寸

瓦型导轨侧面尺寸：

```text
side_projected_slot_height = slot_base_height + side_cut_in_allowance
side_clearance_height = guide_outer_height - slot_base_height - guide_thickness - upper_cavity_sagitta + wheel_cut_allowance
```

方块导轨侧面砂轮吃入统一使用成型磨前厚度中值：

```text
requested_cut_in_depth = preform_block_thickness_mid * 0.6
natural_opening = 2 * sqrt(80^2 - (80 - requested_cut_in_depth)^2)
opening_limit = product_length * 0.6
actual_opening = min(natural_opening, opening_limit)
effective_cut_in_depth = 80 - sqrt(80^2 - (actual_opening / 2)^2)
```

当自然开口未超限时，`effective_cut_in_depth` 必须等于 `preform_block_thickness_mid * 0.6`；超限时不得修改目标吃入公式，而应移动 R80 圆心，使最终开口不大于 `product_length * 0.6`。`block_side_projected_slot_height` 仍由机台模板配置控制，双头机上上固定为 `12.0`。

双头机（上上）的 `12.0` 是型腔投影下沿高度，也是截面槽底距导轨下沿高度；投影上沿必须再加真实
`guide_thickness`；砂轮有效吃入量只用于移动 R80 圆心，不得作为型腔厚度。

双头机（上下）方块磨前侧视图只保留型腔上下两条虚线。下边界在下 R80 处断开，上边界在上 R80 处断开；不得保留模板中的平行偏移副本形成重影。下、上 R80 的冠点分别进入型腔 `effective_cut_in_depth`，两条边界随当前导轨厚度同步重建。

618 在磨前方块输入下的型腔上下两条绿色虚线均必须在 R80 缺口范围内断开，任何 `SIDE_DERIVED` 线段不得穿过砂轮弧；其他磨前形状仍按上述 `3/4` 条规则生成并截断实际相交的投影线。

R80 相关尺寸的定义点规则：半径标注为“圆心 → 真实弧顶”；吃入量和关键高度为“同 X 基准点 → 真实弧顶”。文字位置允许为避让而偏移，但 `defpoint2`、`defpoint3` 或半径目标点不得落在圆弧肩点、切点或历史模板坐标。位于导轨水平跨度内的侧视竖直关键高度、净空与局部吃入深度标注（如 `12.14`、`0.91`、双导轨局部吃入量），文字统一外移至导轨上沿上方（上砂轮）或下沿下方（下砂轮）并延长竖直尺寸线；三头机单导轨（下上）的下砂轮缺口开口标注（如 `24.00`）外移至导轨下沿下方左侧，双导轨 `R80.00` 半径文字块引线避让 `SIDE_CAVITY` 虚线，均不得压盖型腔虚线、中心线或圆弧轮廓。

三头机单导轨（上上）不同：截面中的 `3` 为固定上口余量，不固定型腔底部高度：

```text
side_projected_slot_height = guide_outer_height - block_fixed_top_gap - guide_thickness
block_fixed_top_gap = 3.0
```

型腔投影下沿为 `side_projected_slot_height`，上沿为
`side_projected_slot_height + guide_thickness`。两条投影线的间距必须等于
截面真实 `guide_thickness`，不得以受开口限制后的砂轮吃入量代替。对应的
上砂轮净空为 `block_fixed_top_gap + effective_upper_cut_in_depth`。

默认：

- `slot_base_height = 12.0`
- `side_cut_in_allowance = 0.50`
- `guide_outer_height = 27.0`
- `wheel_cut_allowance` 按磨前厚度目标和缺口上限反算

示例：

```text
pre_grinding_spec = R17.45*R17.45*6.20(-0.02/-0.04)*15.5*1.65
guide_thickness = 1.83
upper_cavity_sagitta = 17.45 - sqrt(17.45^2 - (6.20 / 2)^2) = 0.277566
opening_limit = 15.5 * 0.6 = 9.30
effective_upper_cut_in_depth = 80 - sqrt(80^2 - (9.30 / 2)^2) = 0.135255
side_projected_slot_height = 12.0 + 0.50 = 12.50
side_clearance_height = 27.0 - 12.0 - 1.83 - 0.277566 + 0.135255 = 13.027689
```

`side_projected_slot_height` 继续用于内部计算和报告。当该高度不是实际型腔投影边界时，
release 不输出辅助尺寸；当前包括双头机（上下）的 `12.50`、双头机（上上）的
`12.50` 和三头机单导轨（上上）的动态投影基准。618 磨床的 `20.90` 对应真实固定
投影边界，继续保留。

模板中的历史型腔投影线必须在重建前全部归入受控型腔图层并清除（例如 `double_head_up_down` 须扫描导轨全内腔 `(lower_y + 0.5, upper_y - 0.5)` 且覆盖全部工艺类型）。单导轨复制 `side_template.dxf` 时必须按侧视图区域边界（`template_min_x` / `template_min_y` / `template_max_y` / `right_x`）过滤，仅保留侧视本体及左端邻接的垂直度形位公差框，跳过重复图框 `INSERT`、截面区文字、空文字及视区外历史残余。校验应同时检查
`SIDE_DERIVED` 中的当前投影层数（不得按 `expected_y` 预过滤）和 `SIDE_TEMPLATE` 中是否残留旧的 DASHED 投影线。

## 输出要求

## 方块磨前的机台固定基准

方块磨前产品的侧视图不得使用跨机型默认尺寸。`block_side_mode` 必须由
`templates/<machine_id>/config.yaml` 显式定义；缺失模式或其必需参数时，生成必须失败，
不得回退到其他机台的 `18.0 mm` 投影高度。

机台固定槽底基准由 `section_slot_base_height` 控制，产品形态不得改写它。产品只可影响
导轨厚度、砂轮吃入和由这些量派生的 R80 圆弧。

三头机单导轨（下上）的 `block_to_bread_rectangular` 使用：

```text
slot_base_height = section_slot_base_height = 12.0
requested_cut_in_depth = preform_block_thickness_mid * 0.6
lower_wheel_key_height = slot_base_height + effective_lower_cut_in_depth
upper_wheel_key_height = outer_height - slot_base_height - guide_thickness
                         + effective_upper_cut_in_depth
```

所有机台、所有磨前形状的上下砂轮目标吃入均按 `preform_thickness_mid * 0.6` 计算。若自然开口超出 `product_length * 0.6`，通过移动圆心得到有效吃入深度。下、上 R80 圆心必须分别从上述两项关键高度派生；release 同时校验槽底基准、R80 圆心、关键高度和对应 DIMENSION 定义点。

`preview.png` 是供生成结果页快速复核的截面预览，应能看到：

- 仅导轨截面图，不绘制侧面投影图；
- 槽口；
- `R_form`；
- `slot_width`；
- `guide_thickness`；
- 上口、型腔下沿、导轨外形和避空等关键截面尺寸标注。

侧面投影及其 `side_projected_slot_height`、`side_clearance_height` 仍是 release
DXF 的受控派生几何和校验项，但不进入 PNG 预览，避免缩小截面和干扰操作员复核。

release DXF 中侧面派生尺寸的显示文字、DIMENSION 定义点和几何实测值必须一致。

三头机双导轨（下上上）的第二节两个上砂轮，以及总装图对应的两个上砂轮，
必须重新计算圆心、弧段端点和外轮廓连接线。上砂轮以当前最高型腔投影线为
基准，按公共吃入公式和产品长度开口限制向下切入；不能沿用模板半圆槽位置。
方块磨前的该基准为 `bottom_y + section_slot_base_height + guide_thickness`；
同 R 瓦型磨前还须加上当前上弧矢高。型腔虚线按最终圆弧真实交点断开。
上砂轮关键高度取外框顶部到最终弧顶的距离，不保留模板固定 `12.70 mm`。
两节局部图及总装图的六个砂轮均输出 `wheel_notch_geometry_audit` 并参与 release 门禁。
