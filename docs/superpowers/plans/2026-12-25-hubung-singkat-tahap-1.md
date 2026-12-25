# Hubung singkat lengkap tahap 1: gangguan satu titik — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a single-point fault study to NUSAGRID's Hubung singkat tab:
- fault at a bus, or at a line at p % on one circuit;
- 3F, 2F, 2F-T and 1F-T, with fault impedance;
- phase currents and 3I0 per branch end, source contributions and residual voltages;
- a native sequence-network solver cross-checked with pandapower.

The stage also adds neutral earthing (Rn + jXn) and three-winding transformer support to short circuit, both for the new study and for the existing all-bus scan.

**Architecture:**
- **New engine modules:**
  - `engine/fault_case.py` turns the topology-reduced model into IEC 60909 sequence admittance matrices. The element impedances equal pandapower's `calc_sc` impedances.
  - `engine/fault_native.py` solves one fault by Thevenin/Zbus-column superposition.
  - `engine/fault.py` runs the study on a `Network` and maps results back to model elements.
- **Presentation:** `present_study` gets the tables and overlay, `export_study` the workbook.
- **UI:** `UiState` and `ShortCircuitPage` get the "Satu titik" mode; the canvas and map draw the fault marker.
- **All-bus scan:** stays on pandapower, extended with `trafo3w` and neutral impedance. Islands pandapower cannot represent fall back to the native solver bus by bus.

**Tech Stack:** Python 3.13, numpy, scipy.sparse (already present via pandapower), pandapower 3.5.6 (cross-check and all-bus scan), PySide6 6.12, pytest.

**Spec:** `docs/superpowers/specs/2026-12-25-hubung-singkat-lengkap-design.md`. Stage 1 covers §2 Tahap 1, §5, §6 C, §7 (all), §10 (first bullet), §11 (stage-1 bullets), and §13 items 1–3. Read §7 and §13 before any task.

## Global Constraints

- No new dependencies. Python 3.13, PySide6 6.12, pandapower 3.5.6.
- **Tests:**
  - Tests never use the internet and never write the registry (QSettings go to INI via conftest).
  - Run with `.venv/Scripts/python.exe -m pytest <files> -q -p no:cacheprovider`. Qt tests need `QT_QPA_PLATFORM=offscreen`.
  - Performance tests are marked `slow` and are run only on mains power.
- **Undo:**
  - Undo history is copy-on-write: commands mutate only through `Document._work()`, and only after `net.own(kind, id)`.
  - `NUSAGRID_HISTORY_CHECK=1` (set by conftest) makes `_commit` raise on shared mutation.
- **New model fields are optional:**
  - Add them to `core/model.OPTIONAL_KEYS`.
  - A model that leaves them empty must produce the same dict, `model_hash` and Excel file as before (spec §5).
  - The existing pattern for this is `vk0`/`vkr0`.
- **No silent changes to the existing all-bus results:**
  - On models without trafo3 and without neutral-earthing data, `run_short_circuit` results must stay identical (spec §4, §11).
  - Every typical value used must be reported as SC01 through `TypicalLog`.
- **Language:** UI text, findings and docs are Indonesian, in the existing style (comma decimals via `fmt.fm`). Code identifiers are English or the existing Indonesian names.
- **Right panel:** 380 px wide. The minimum window is 1280×620. The result tables draw at most 80 rows.
- **Overlay interface:** the overlay returned by `UiState.canvas_view()` keeps the interface `bus(id)`, `site(bus_ids)`, `branch(kind, id)`, `bus_status(id)` and `branch_status(kind, id)`, returning `engine.overlay.Tag`. Skematik and map stay study-agnostic.
- **The model is never mutated by a study.** A fault on a line splits it only in the computation copy.
- **Commits:** every commit message ends with the trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never push.
- **Fault kinds:** the identifiers are exactly `"3ph"`, `"2ph"`, `"2ph_g"` and `"1ph"`. The UI texts are "3 fasa", "2 fasa", "2 fasa ke tanah" and "1 fasa ke tanah".
- **New finding codes**, with these codes and severities (spec §7.5):
  - SC07 caution: native vs pandapower Ik" differ > 1 %;
  - SC08 alarm: fault point cannot be computed;
  - SC09 info: fault current < 0.1 kA.

## Review Focus

1. **Island whose only sources are inverters (current sources).** There is no voltage source, so Y1 is singular. Expected: SC08 with the text "pulau hanya berisi sumber arus (inverter)". No exception and no NaN. Test in Task 4.
2. **1F-T or 2F-T fault on a part of the network with no zero-sequence path to ground** (all transformers D on that side, or ungrounded Y). Expected:
   - 1F-T current = 0 and SC09;
   - 2F-T equals 2F;
   - no singular-matrix error.
   Tests in Tasks 3 and 4.
3. **Fault point that does not exist in the selected variant:** a bus or line with `cod` > year, a deleted element, or a line opened by a switch. Expected: status "blocked" and SC08 with the element named. Test in Task 4.
4. **Fault at a bus merged into another by a closed bus-bus switch.** Expected: the representative bus's result, with the point still labelled with the chosen bus. Branches taken out by an open switch get no rows. Test in Task 4.
5. **Line with `ckt` = 2.** Expected:
   - at pos 0 and 100, the fault current equals the bus fault at that end within 1e-6 relative;
   - at pos 50 on circuit 1, circuit 2 carries a different current from circuit 1;
   - both circuits appear as separate rows.
   Test in Task 4.

---

### Task 1: Neutral earthing and trafo3 zero-sequence data

**Files:**
- Modify: `nusagrid/core/model.py`, `nusagrid/core/excel_io.py`, `nusagrid/core/viewmodel.py`, `nusagrid/core/validate.py` (only if numeric range checks live there; otherwise wherever Excel and panel parsing reject negative numbers)
- Test: `tests/test_model_fields.py`, `tests/test_excel_io.py`, `tests/test_viewmodel.py`

**Interfaces:**
- Produces:
  - **`Trafo` optional fields** (all `Optional[float] = None`, in ohm, at that winding's rated voltage side): `rn_hv`, `xn_hv`, `rn_lv`, `xn_lv`.
  - **`Trafo3` optional fields:**
    - `vk0_hm`, `vk0_hl`, `vk0_ml`, `vkr0_hm`, `vkr0_hl`, `vkr0_ml` (%);
    - `rn_hv`, `xn_hv`, `rn_mv`, `xn_mv`, `rn_lv`, `xn_lv` (ohm).
  - All of them are appended to `OPTIONAL_KEYS`.
  - Empty means solidly earthed (for YN windings) and Z0 = Z1 per pair for trafo3 (a typical value, reported later by the engine).
- **Excel columns:**
  - Trafo sheet: "Rn HV (ohm)", "Xn HV (ohm)", "Rn LV (ohm)", "Xn LV (ohm)".
  - Trafo 3 belitan sheet: "Vk0 HV-MV (%)", "Vk0 HV-LV (%)", "Vk0 MV-LV (%)", "Vkr0 HV-MV (%)", "Vkr0 HV-LV (%)", "Vkr0 MV-LV (%)", "Rn HV (ohm)", "Xn HV (ohm)", "Rn MV (ohm)", "Xn MV (ohm)", "Rn LV (ohm)", "Xn LV (ohm)".
  - All optional, placed after the existing zero-sequence or vector-group columns.
- **Properties panel (`viewmodel.SPEC`):** the four trafo neutral fields, and the six trafo3 neutral fields, under a "Pentanahan netral" label in the existing style. Negative values are rejected the same way other non-negative fields are.

- [ ] **Step 1: Write failing tests**
  - `test_model_tanpa_pentanahan_kamusnya_tetap`: `sample_network()` to dict equals the dict before the change (compare `model_hash` with a value computed from a copy that never had the fields).
  - `test_pentanahan_bertahan_di_excel(tmp_path)`: set `rn_hv=40.0` on a trafo with `vg="YNd11"` and `vk0_hm=11.0, rn_mv=5.0` on a trafo3, save to xlsx, load back, and check the values are equal.
  - `test_panel_mengisi_rn_dan_undo`: edit `rn_hv` via the viewmodel path used by other trafo fields, check the value, `doc.undo()`, check None.
  - `test_rn_negatif_ditolak`: entering -1 is rejected in the panel, and in the Excel import (row issue, as for other negative fields).
- [ ] **Step 2:** Run them and check they fail on the missing attributes.
- [ ] **Step 3:** Add the fields, the Excel `XCol`s, the SPEC entries and the validation, following the `vk0`/`vkr0` pattern.
- [ ] **Step 4:** Run `tests/test_model_fields.py tests/test_excel_io.py tests/test_viewmodel.py tests/test_document.py tests/test_engine_shortcircuit.py` and check they pass.
- [ ] **Step 5:** Commit: "Data pentanahan netral trafo dan urutan nol trafo 3 belitan".

### Task 2: IEC 60909 sequence networks (`engine/fault_case.py`)

**Files:**
- Create: `nusagrid/engine/fault_case.py`
- Modify: `nusagrid/engine/typical.py` (only for `trafo3_vector_group: str = "YNyn0d5"` and its `lines()` text)
- Test: `tests/test_fault_case.py`

**Interfaces:**
- Consumes:
  - `core.topology.reduce(net, year) -> Reduced` (`.net`, `.alias`, windings carry `.trafo3`);
  - `engine.typical.Typicals` and `TypicalLog`;
  - the element helpers in `engine.pp_net` (`line_zero`, `trafo_zero`, `machine_sn`, `machine_xdss`, `grid_sk`, `vector_group`). Reuse them; do not re-derive the typical rules.
- Produces:

```python
@dataclass(frozen=True)
class FaultPoint:
    kind: str           # "bus" | "line"
    id: str             # model bus id or line id
    pos: float = 0.0    # line only: % from end a, 0..100
    circuit: int = 1    # line only: 1..ckt

@dataclass
class SeqBranch:
    kind: str           # "line" | "trafo" | "trafo3"
    id: str             # model element id
    part: str           # "" | "a" | "b" (halves of a split circuit) | "hv" | "mv" | "lv" (trafo3 winding)
    circuit: int        # 0 = all circuits of the line aggregated; k >= 1 = circuit k split out
    f: int              # bus index of end a (line/trafo) or outer winding bus (trafo3)
    t: int              # bus index of end b, or the trafo3 star bus

@dataclass
class VSource:          # voltage source (ext grid or synchronous machine with hidden step-up)
    gen: str; at: int   # gen id; bus index where its shunt admittance sits (hidden terminal for machines)
    y: tuple            # (y0, y1, y2) shunt admittance, pu

@dataclass
class ISource:          # inverter (current source, positive sequence only)
    gen: str; at: int; i_pu: float   # k x In in pu of the system base

@dataclass
class FaultCase:
    buses: list         # computation bus ids; hidden/aux buses get ids "<gen>:terminal", "<line>@<pos>"
    model_bus: list     # model bus id per index, or "" for hidden/aux/star buses
    kv: np.ndarray      # (n,) nominal kV
    c: np.ndarray       # (n,) IEC voltage factor for the case (same rule as pandapower)
    Y: tuple            # (Y0, Y1, Y2) scipy.sparse.csc_matrix (n, n), pu, incl. VSource shunts
    Yf: tuple           # (Y0f, Y1f, Y2f) (m, n): current entering branch i at its f end = Yf[i] @ V
    Yt: tuple           # (Y0t, Y1t, Y2t) (m, n): current entering branch i at its t end
    branches: list      # [SeqBranch], row i of Yf/Yt
    vsources: list      # [VSource]
    isources: list      # [ISource]
    base_mva: float
    fault_bus: int      # index of the fault bus (the aux bus for a line point)
    log: TypicalLog

def build_fault_case(net: Network, year: int, island_bus_ids: list, point: FaultPoint,
                     case: str, typ: Typicals, base_mva: float = 100.0) -> FaultCase
```

- **Rules:**
  - Impedances equal pandapower `calc_sc` for the same element data and case:
    - lines without capacitance;
    - transformers with the correction factor KT;
    - synchronous machines as a power station unit with KS (same hidden step-up as `pp_net.add_sc_source`);
    - external grids from Sk", R/X and X0/X with the max/min ratio;
    - zero sequence per vector group, including pandapower's mag0/si0 split;
    - neutral impedance 3·Zn added after KT, referred to the earthed winding's bus voltage.
  - Read `pandapower/shortcircuit/impedance.py`, `ppc_conversion.py` and `pandapower/pd2ppc_zero.py` and mirror them.
  - Trafo phase shift goes into Y1 as +shift and Y2 as −shift, as in `unbalanced_native.sequence_networks`.
  - **Trafo3:**
    - each winding is a star branch from the winding bus to the star bus;
    - positive sequence comes from the pairs, as in `topology.trafo3_windings`;
    - zero sequence comes from `vk0_*`/`vkr0_*` pairs, with Z0 = Z1 per pair when empty (logged "Vk0");
    - the winding letter in `vg` decides connectivity: YN connects through 3·Zn, Y is open, D is a shunt from the star side of that winding to reference and is open to the outer bus;
    - an empty `vg` uses `typ.trafo3_vector_group` (logged "vector group").
  - **Line point:**
    - circuit `point.circuit` of the line is taken out of the aggregate (the rest stays as one branch with `circuit=0`, or none when `ckt == 1`);
    - that circuit is split at `pos` into parts "a" (end a to the aux bus) and "b" (aux bus to end b);
    - `pos` 0 or 100 puts the fault bus on the end bus with no aux bus.
- **Errors:** raise `ValueError` with an Indonesian message when the point is not in `island_bus_ids`. Task 4 turns it into SC08.

- [ ] **Step 1: Write failing tests**
  - `test_impedansi_sama_dengan_pandapower` (parametrized over the sample model years and `tests/data/ieee14.json`; skip when pandapower is unavailable):
    - for every model bus, the Zbus diagonal is computed by solving `Y1` and `Y0` (a dense solve is fine in tests);
    - Zbus1[k,k]·Zbase equals pandapower `res_bus_sc` `rk_ohm + j xk_ohm` for `fault="3ph"`, and Zbus0 equals `rk0_ohm + j xk0_ohm` for `fault="1ph"`;
    - relative tolerance 1e-3, both cases "max" and "min".
  - `test_titik_saluran_memecah_satu_sirkuit`: a `ckt=2` line at pos 30, circuit 1. Branch rows are `("line", id, "", 0)`, `("line", id, "a", 1)` and `("line", id, "b", 1)`. The series impedances of parts a + b equal one circuit, and the aggregate row is the other circuit.
  - `test_titik_saluran_ujung_tanpa_bus_bantu`: at pos 0 and 100, `fault_bus` is the end bus index and the bus count is unchanged.
  - `test_netral_menambah_tiga_zn`: a YNd11 trafo with `rn_hv=40`. Zbus0 at the HV bus with the source behind the D side increases by exactly 3·40 Ω in parallel-path terms (check against the hand formula). The same model without `rn_hv` gives identical Y0 to before.
  - `test_trafo3_ynyn0d5_urutan_nol`:
    - Zbus0 at the HV bus equals a hand-computed star network: Z0 of the HV winding in series with (Z0 of the LV winding shunted by the delta) parallel with the MV branch to a grounded source;
    - also check that the D winding blocks zero sequence to its outer bus (Zbus0 at the LV bus is infinite, i.e. the LV bus is floating in Y0).
  - `test_trafo3_sama_dengan_pandapower_3ph`: a model with a trafo3 with complete data; Zbus1 matches pandapower `trafo3w` `rk/xk` within 1e-3.
- [ ] **Step 2:** Run `tests/test_fault_case.py` and check it fails on the import error.
- [ ] **Step 3:** Implement `build_fault_case` and the dataclasses.
- [ ] **Step 4:** Run `tests/test_fault_case.py` and check it passes.
- [ ] **Step 5:** Commit: "Jaringan urutan IEC 60909 untuk gangguan satu titik".

### Task 3: Fault solver (`engine/fault_native.py`)

**Files:**
- Create: `nusagrid/engine/fault_native.py`
- Test: `tests/test_fault_native.py`

**Interfaces:**
- Consumes: `FaultCase` (Task 2). Reuse `A` and `C` from `engine.unbalanced_native` for the Fortescue transform.
- Produces:

```python
KINDS = ("3ph", "2ph", "2ph_g", "1ph")

@dataclass
class FaultSolution:
    i_seq: np.ndarray      # (3,) fault current, sequence 0/1/2, complex pu (phasor solution)
    i_abc: np.ndarray      # (3,) fault current phases a/b/c, complex pu
    ikss_iec_pu: float     # IEC Ik" magnitude (current sources added as magnitudes, as pandapower); for 2ph_g = max |i_abc|
    v_seq: np.ndarray      # (3, n) bus sequence voltages during the fault, pu
    i_f: np.ndarray        # (3, m) sequence current entering each branch at its f end, pu
    i_t: np.ndarray        # (3, m) at its t end
    i_vsrc: np.ndarray     # (3, len(vsources)) sequence current delivered by each voltage source into the network
    floating0: bool        # fault bus has no zero-sequence path to ground

def solve_fault(case: FaultCase, kind: str, zf_ohm: complex = 0j) -> FaultSolution
```

- **Method** (spec §7.1). E = c[k] at the fault bus k. Zf goes to pu on the base of bus k.
  1. Factorize each Y once with `scipy.sparse.linalg.splu`.
  2. Inverter injections Ij = i_pu·(−j) (purely reactive, lagging E) give prefault V1' = E + Z1[:, j]·Ij. Thevenin voltage Vth = V1'[k].
  3. Zs = Zbus_s[k, k] from one solve per sequence. A floating zero-sequence component of bus k (no shunt to reference in Y0 reachable from k) means Z0 = ∞ and no Y0 solve.
  4. Sequence fault currents:
     - 3ph: I1 = Vth/(Z1+Zf);
     - 2ph (b–c): I1 = Vth/(Z1+Z2+Zf), I2 = −I1;
     - 2ph_g (b–c–g, Zf to ground): I1 = Vth/(Z1 + Z2∥(Z0+3Zf)), I2 = −I1·(Z0+3Zf)/(Z2+Z0+3Zf), I0 = −I1·Z2/(Z2+Z0+3Zf); with Z0 = ∞ it reduces to 2ph with Zf = 0;
     - 1ph (a–g): I0 = I1 = I2 = Vth/(Z0+Z1+Z2+3Zf); with Z0 = ∞ all are 0.
  5. V_s = V_pre,s − Zbus_s[:, k]·I_s (V_pre,0 = V_pre,2 = 0). Branch currents are Yf_s @ V_s and Yt_s @ V_s. The voltage source current is y·(E_src − V) for sequence 1, with E_src = c at the source's bus, and −y·V for sequences 0 and 2.
  6. `ikss_iec_pu` mirrors pandapower `shortcircuit/currents.py` for 3ph, 2ph and 1ph with current sources (`_calc_ikss`, sgen part), so the cross-check in Task 4 compares like with like.

- [ ] **Step 1: Write failing tests** on hand-built `FaultCase` objects (a source with known Z1/Z2/Z0, a line, no pandapower):
  - `test_rumus_empat_jenis_gangguan`: for each kind, with Zf = 0 and Zf = 5+2j Ω, `i_seq` equals the closed-form formulas above to 1e-9 relative.
  - `test_kcl_di_titik_gangguan`: on a meshed 4-bus case with two sources, for each kind, the per-phase sum of branch currents arriving at the fault bus (f/t sign handled) plus the shunt currents there equals `i_abc` to 1e-6 relative.
  - `test_tanpa_jalur_urutan_nol`: the fault bus is behind a D winding. 1ph gives |i_abc| = 0 and `floating0` True; 2ph_g equals 2ph with Zf = 0; no warnings are raised (`pytest.warns` none / `np.errstate` clean).
  - `test_zf_sangat_besar`: Zf = 1e6 Ω gives finite currents < 1e-3 pu and no NaN.
  - `test_sumber_arus_menambah_arus`: adding one ISource raises `ikss_iec_pu` by exactly |Z1[k,j]/Z1[k,k]|·i_pu for 3ph.
- [ ] **Step 2:** Run `tests/test_fault_native.py` and check it fails.
- [ ] **Step 3:** Implement `solve_fault`.
- [ ] **Step 4:** Run `tests/test_fault_native.py` and check it passes.
- [ ] **Step 5:** Commit: "Solver gangguan satu titik pada jaringan urutan".

### Task 4: Fault study on the model (`engine/fault.py`)

**Files:**
- Create: `nusagrid/engine/fault.py`
- Modify: `nusagrid/engine/shortcircuit.py` (only to add the SC07–SC09 entries to `RULES` and export `FAULT_TEXT` entries for `"2ph_g"`)
- Test: `tests/test_engine_fault.py`

**Interfaces:**
- Consumes: Tasks 2 and 3 (`FaultPoint` is imported from `engine.fault_case` and re-exported by `engine.fault`); `convert._check_data`, `validate.components`, `topology.reduce`, `convert.model_buses`, `postprocess.model_hash`, `pp_net` builders (cross-check).
- Produces:

```python
@dataclass
class FaultOptions:
    kind: str = "3ph"
    case: str = "max"
    rf_ohm: float = 0.0
    xf_ohm: float = 0.0
    base_mva: float = 100.0
    cross_check: bool = True
    typicals: Typicals = field(default_factory=Typicals)

@dataclass
class FaultEnd:
    bus: str                 # model bus id at this end ("" for a trafo3 star end)
    i_abc_ka: tuple          # 3 complex, current entering the branch at this end
    i0x3_ka: complex         # 3·I0 entering the branch at this end

@dataclass
class FaultBranchResult:
    kind: str; id: str; name: str
    circuit: int             # 0 = aggregated circuits; k = circuit k of the faulted line (parts a+b merged into one row)
    winding: str             # "" or "hv"/"mv"/"lv"
    ends: tuple              # (FaultEnd at end a / winding bus, FaultEnd at end b / star)
    forward: Optional[bool]  # True: fault current flows from end a to end b (toward the fault); None: no current
    i_max_ka: float          # largest phase magnitude over both ends
    i0x3_max_ka: float

@dataclass
class FaultSourceResult:
    gen: str; name: str; i_abc_ka: tuple; i_max_ka: float

@dataclass
class FaultBusResult:
    id: str; name: str; kv: float; v_abc_pu: tuple; v_min_pu: float

@dataclass
class FaultResult:
    status: str              # "ok" | "blocked" | "failed"
    year: int
    point: FaultPoint
    options: FaultOptions
    i_abc_ka: tuple = ()     # 3 complex
    i_seq_ka: tuple = ()
    ikss_ka: Optional[float] = None   # IEC Ik" (headline)
    ie_ka: Optional[float] = None     # earth current |3I0| for 2ph_g and 1ph
    branches: list = field(default_factory=list)   # [FaultBranchResult], sorted by i_max_ka descending
    sources: list = field(default_factory=list)    # [FaultSourceResult]
    buses: dict = field(default_factory=dict)      # model bus id -> FaultBusResult
    issues: list = field(default_factory=list)
    typical: list = field(default_factory=list)
    check: Optional[tuple] = None     # (native_ka, pandapower_ka) when the cross-check ran
    meta: dict = field(default_factory=dict)

def run_fault(net: Network, year: int, point: FaultPoint,
              options: Optional[FaultOptions] = None, now: Optional[datetime] = None) -> FaultResult
```

- **Rules:**
  - Data checks and blocking work as in `run_short_circuit`.
  - A point that is not operating in the variant gives SC08 and "blocked". This covers a bus with `cod` > year, a missing id, a line opened by a switch (absent from `reduce`), and `circuit` > `ckt`.
  - A bus-bus switch member resolves through `topo.alias`.
  - An island without a voltage source gives SC08: "Titik gangguan berada di pulau tanpa sumber tegangan" (or "pulau hanya berisi sumber arus (inverter)" when only ISources exist).
  - Split parts a and b of the faulted circuit are reported as one row whose ends are the line's end a and end b.
  - A trafo3 gives one row per winding.
  - `forward` is True when |V1| at end a > |V1| at end b by more than 1e-9 pu, False when the reverse holds, and None when the branch current is below 1e-6 pu.
  - `ikss_ka < 0.1` gives SC09.
  - Cross-check: when `point.kind == "bus"`, Zf = 0, kind is 3ph, 2ph or 1ph, pandapower is available, and every trafo with neutral data is representable in pandapower (at most one earthed-side `rn`/`xn` per trafo, no trafo3 neutral), run `calc_sc(bus=…)` on the island built with the `pp_net` builders. A difference > 1 % gives SC07, with both numbers in the detail text. Otherwise skip the cross-check and add an assumption line saying why.
  - **Meta**, the same keys as `shortcircuit._meta`, plus:
    - "point" (text);
    - "kind";
    - "zf_ohm";
    - an assumptions entry: "Kopling bersama urutan nol antarsirkuit paralel diabaikan." whenever the faulted line has `ckt` > 1 or a parallel line shares both ends;
    - "Sumber arus (inverter) diinjeksikan sebagai arus reaktif murni k x In pada urutan positif.".
  - SC01 is reported from the case log.
  - The model is never mutated: assert in tests that `model_hash` is unchanged.

- [ ] **Step 1: Write failing tests**
  - `test_cocok_dengan_pandapower_model_contoh` (parametrized: sample-model years × 3ph/2ph/1ph × max/min, at every 5th bus; skip without pandapower): `res.ikss_ka` is within 1 % of `run_short_circuit(...).buses[b].ikss_ka[kind]`, `res.check` is set, and there is no SC07.
  - `test_pulau_hanya_inverter` (Review Focus 1): SC08 with "sumber arus (inverter)", status "blocked", no exception.
  - `test_gangguan_tanah_tanpa_pentanahan` (Review Focus 2): fault on the D side gives 1ph `ikss_ka == 0` and SC09; 2ph_g `ikss_ka` equals 2ph.
  - `test_titik_tidak_beroperasi` (Review Focus 3): parametrized over a bus with `cod` > year, an unknown id, a line opened by a bc switch, and `circuit=3` on a `ckt=2` line. Each gives "blocked" with SC08 naming the element.
  - `test_bus_digabung_saklar` (Review Focus 4): a fault at a member bus equals the fault at the representative bus, and the opened branch has no row.
  - `test_saluran_dua_sirkuit` (Review Focus 5):
    - pos 0 and 100 equal the bus faults at end a and end b within 1e-6 relative;
    - pos 50 circuit 1 gives two rows for the line (circuit 0 and circuit 1) with different `i_max_ka`;
    - the "Kopling bersama…" assumption is present.
  - `test_arah_menuju_gangguan`: on a radial chain A–B–C with the source at A and a fault at C, every branch has `forward is True` with a→b oriented toward C. Reversing one line's a/b gives `forward is False` for it.
  - `test_kcl_cabang_di_bus_gangguan`: the per-phase sum of `i_abc_ka` entering the faulted bus from its branches equals `res.i_abc_ka` within 1e-6 relative (sample model, 1ph and 2ph_g).
  - `test_model_tidak_berubah`: `model_hash` is the same before and after a line-point fault.
  - `test_netral_menurunkan_arus_tanah`: on the sample model, a 20 kV-side YN trafo with `rn_lv=40` reduces the 1ph fault current at that bus to below 1/10 of the solid value. 3ph is unchanged.
  - `test_kinerja_2000_bus` (`@pytest.mark.slow`): on `tests/test_perf_pf.spread_2000()` (import the builder), `run_fault` at a middle bus takes ≤ 0.5 s as the median of 3 runs after one warm-up.
- [ ] **Step 2:** Run `tests/test_engine_fault.py -m "not slow"` and check it fails.
- [ ] **Step 3:** Implement `run_fault` and the dataclasses.
- [ ] **Step 4:** Run `tests/test_engine_fault.py` (including slow, on mains) and `tests/test_engine_shortcircuit.py`, and check they pass.
- [ ] **Step 5:** Commit: "Studi gangguan satu titik: hasil cabang, sumber, tegangan, cek silang".

### Task 5: Trafo3 and neutral earthing in the all-bus scan

**Files:**
- Modify: `nusagrid/engine/shortcircuit.py`, `nusagrid/engine/pp_net.py`
- Test: `tests/test_engine_shortcircuit.py`, `tests/test_studi_topologi.py`

**Interfaces:**
- Consumes: Tasks 1–4 (`build_fault_case` and `solve_fault` for the fallback).
- Produces:
  - `run_short_circuit` with the same signature and result type.
  - New `pp_net.add_trafo3_sc(ppn, t3: Trafo3, kv_of, typ, log) -> int`, which creates a pandapower `trafo3w` with `vector_group` and the zero-sequence pair data.
  - `add_trafo` sets `rn_ohm`/`xn_ohm` from the earthed winding.

- **Rules:**
  - In each island, windings from `reduce` that carry `.trafo3` are skipped. One `trafo3w` is added per original `Trafo3` (end buses via `topo.alias`), and the star bus is not created.
  - **Native fallback.** When pandapower cannot represent an element in the island, that island is computed with the native solver for every bus, for 3ph, 2ph and 1ph, Ik" only (ip/ith None). This covers:
    - a trafo with neutral data on both windings;
    - any trafo3 neutral data;
    - a trafo3 vector group outside pandapower's supported set (see the `pd2ppc_zero._add_trafo3w_sc_impedance_zero` branches).
  - The fallback adds the assumption "Pulau … dihitung mesin native (pandapower tidak mendukung …); ip dan Ith tidak dihitung.".
  - SC06 remains only for a trafo3 with incomplete data (`topology.complete` is False). Update the SC06 text to "Data trafo tiga belitan tidak lengkap".
  - Models with no trafo3 and no neutral data must give identical results: compare the full result before and after on the sample model.

- [ ] **Step 1: Write failing tests**
  - `test_hasil_lama_tidak_berubah`: for each sample year and case, the results of `run_short_circuit` are equal to golden values computed at the start of this task from `main`. Store them in the test as a small dict of 5 buses × 3 faults, rounded to 1e-6.
  - `test_trafo3_dihitung_semua_bus`: a model with a complete trafo3 has no SC06, all buses are computed, and the 3ph values equal `run_fault` at the same bus within 1 %.
  - `test_trafo3_data_tidak_lengkap_sc06`: SC06 with the new text.
  - `test_netral_pada_pandapower`: `rn_lv=40` on a YN-earthed LV side gives the same 1ph value as `run_fault` within 1 %.
  - `test_fallback_native`: a trafo with `rn_hv` and `rn_lv` both set gives the island computed, the assumption line present, and `ip_ka is None`.
- [ ] **Step 2:** Run the tests and check they fail.
- [ ] **Step 3:** Implement the changes.
- [ ] **Step 4:** Run `tests/test_engine_shortcircuit.py tests/test_studi_topologi.py tests/test_engine_fault.py` and check they pass.
- [ ] **Step 5:** Commit: "Hubung singkat semua bus: trafo 3 belitan dan pentanahan netral".

### Task 6: Presentation and export of the fault result

**Files:**
- Modify: `nusagrid/engine/present_study.py`, `nusagrid/engine/export_study.py`
- Test: `tests/test_engine_present_study.py`, `tests/test_engine_export.py`

**Interfaces:**
- Consumes: `FaultResult` (Task 4), `Tag`, `Table`/`Column`/`Cell`/`TableRow`, `RCol`/`RTable`/`write_workbook`.
- Produces:

```python
def fault_is_current(res, net, year: int, point: FaultPoint, options: FaultOptions) -> bool
def fault_cards(res) -> list                 # same card shape as sc_cards: fault current, earth current, voltage minimum
def fault_branch_table(res) -> Table         # columns: Cabang, Ujung, I maks (kA), 3I0 (kA); all rows, 80 drawn by UI
def fault_source_table(res) -> Table         # Sumber, I maks (kA)
def fault_bus_table(res) -> Table            # Bus, Va, Vb, Vc (pu), sorted by v_min_pu ascending
def fault_banner(res, stale: bool) -> Optional[tuple]
def fault_headline(res) -> str               # e.g. 'Gangguan 1 fasa ke tanah di GI X: Ik" 12,9 kA'
def fault_basis_rows(res) -> list
class FaultOverlay:                          # same interface as ScOverlay, plus:
    fault_marker: tuple                      # ("bus", bus_id, None) or ("line", line_id, pos_percent)
def export_fault_workbook(res, net, path: str, title: str = "", variant_name: str = "") -> None
```

- **Overlay rules:**
  - `branch(kind, id)` returns a Tag only when the branch's `i_max_ka` ≥ 1 % of `res.ikss_ka`.
  - Text: for 3ph/2ph, `fm(i_max_ka, 2) + " kA"`; for 2ph_g/1ph, `"3I0 " + fm(i0x3_max_ka, 2) + " kA"`.
  - `forward` comes from the result. When there are several rows (circuits, windings), use the row with the largest current, and put all rows in the tip.
  - The tip lists Ia/Ib/Ic and 3I0 per end, and per circuit or winding.
  - `bus(id)` / `site()` text is `"V min " + fm(v_min_pu, 2) + " pu"`. Status is alarm below 0.5 pu, caution below 0.8 pu, ok otherwise.
  - The faulted bus status is "alarm".
- **Workbook sheets:** "Ringkasan", "Cabang", "Sumber", "Tegangan", "Temuan" and "Dasar perhitungan". Use the existing `_head`/`_tail` helpers and the same header rows. Currents are magnitudes in kA with angles in degrees as separate columns.

- [ ] **Step 1: Write failing tests**
  - `test_overlay_gangguan_label_dan_arah`: a 1ph result on the sample model. The faulted bus status is "alarm", the branch tag text starts with "3I0 ", `forward` equals the result row, and a branch below 1 % has no tag.
  - `test_tabel_cabang_urut_arus`: the branch table is sorted by current descending, and the first row is the largest branch.
  - `test_fault_is_current_usang`: a different kind, point, case, Zf or model edit makes it False; the same inputs give True.
  - `test_ekspor_gangguan(tmp_path)`: the workbook has the 6 sheets, and the Ringkasan sheet contains `fm(res.ikss_ka, 2)`.
- [ ] **Step 2:** Run the tests and check they fail.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `tests/test_engine_present_study.py tests/test_engine_export.py` and check they pass.
- [ ] **Step 5:** Commit: "Tampilan dan ekspor hasil gangguan satu titik".

### Task 7: UI state and the "Satu titik" mode

**Files:**
- Modify: `nusagrid/ui/state.py`, `nusagrid/ui/right_panel.py`, `nusagrid/ui/file_actions.py` (export row dispatch), `nusagrid/engine/present_study.py` (only if constants for chips live there, as `ps.SC_CASES` does)
- Test: `tests/test_ui_studies.py`, `tests/test_ui_result_export.py`

**Interfaces:**
- Consumes: Tasks 4 and 6.
- Produces, on `UiState`:
  - `sc_mode: str = "all"` ("all" | "point");
  - `fault_point: Optional[FaultPoint] = None`;
  - `fault_kind: str = "3ph"`, `fault_rf: float = 0.0`, `fault_xf: float = 0.0`;
  - `fault_result = None`;
  - `set_sc_mode(mode)`, `set_fault_point(point | None)`, `set_fault_kind(kind)`, `set_fault_zf(rf, xf)`, `set_fault_pos(pos)`;
  - `fault_status() -> str` ("none" | "fresh" | "stale"), using `fault_is_current` with `sc_case` as the case;
  - `run_fault()`.
- **Behaviour:**
  - `study_status()` and `run_study()` for study "sc" follow `sc_mode`.
  - `canvas_view()` returns `FaultOverlay` in point mode when the result is fresh.
  - **Clearing the fault point:**
    - When the model changes so that the point's element no longer exists, `fault_point` is set to None and the page says "Pilih titik gangguan" (listen to the same document signal `UiState` already uses for staleness).
    - When `ckt` drops below `circuit`, `circuit` is clamped to 1.
- **`ShortCircuitPage`:**
  - under the study picker, a two-chip row "Semua bus" | "Satu titik";
  - in point mode:
    - the point line: element name, or "Belum dipilih";
    - a button "Jadikan titik gangguan", enabled when the current selection is one bus or one line, which sets the point from the selection with pos 50 for a line, circuit 1;
    - the fault kind chips (the four UI texts);
    - for a line, "Posisi (%)" 0–100 and "Sirkuit" 1..ckt;
    - "Rf (ohm)" and "Xf (ohm)" (non-negative);
    - the existing case chips;
  - the result area shows cards, then "Cabang", "Sumber" and "Tegangan bus" tables (80 rows max), then findings and basis, reusing `StudyPage` building blocks;
  - the run button text is "Hitung gangguan";
  - everything fits 380 px; the page scrolls vertically as the others do.
- **Export:** the "Hasil studi lain (.xlsx)" row exports the fault workbook in point mode and the all-bus workbook in all mode. There is no new popover row.

- [ ] **Step 1: Write failing tests**
  - `test_mode_satu_titik_alur_lengkap`: select a bus, switch to point mode, press "Jadikan titik gangguan", choose "1 fasa ke tanah", run. The result is fresh, `canvas_view()` is a `FaultOverlay`, and the cards show Ik".
  - `test_titik_dihapus_dikosongkan`: delete the selected bus, then check `fault_point is None` and the page text is "Pilih titik gangguan".
  - `test_ubah_rf_membuat_usang`: changing Rf after running makes the status "stale".
  - `test_halaman_muat_380`: at window 1280×620 in point mode with a line point, no child widget of the page exceeds the page width (pattern from existing width tests).
  - `test_ekspor_mengikuti_mode(tmp_path)`: in point mode the export writes the 6-sheet fault workbook.
- [ ] **Step 2:** Run the tests and check they fail.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `tests/test_ui_studies.py tests/test_ui_result_export.py tests/test_ui.py` and check they pass.
- [ ] **Step 5:** Commit: "Mode Satu titik pada halaman Hubung singkat".

### Task 8: Fault marker on skematik and map, panel button, docs

**Files:**
- Modify: `nusagrid/ui/canvas.py`, `nusagrid/ui/geomap.py`, `nusagrid/ui/right_panel.py` (properties panel of bus and line), `README.md`, `docs/Catatan-Desain.md`
- Test: `tests/test_ui_overlay.py`, `tests/test_ui_geomap.py`, `tests/test_ui_studies.py`

**Interfaces:**
- Consumes: `FaultOverlay.fault_marker` (Task 6); `UiState.set_fault_point` (Task 7).
- Produces:
  - when the view has a non-None `getattr(view, "fault_marker", None)`, both the skematik and the map draw a lightning-bolt marker:
    - at the bus symbol for "bus";
    - at pos % along the drawn line for "line" (on the map along the route polyline, using `core.route.line_points`);
    - in the alarm colour of the theme, above branch labels, below selection handles;
  - the properties panel of a bus or line gets a button "Jadikan titik gangguan" that calls `set_fault_point` and switches the Analisis tab to Hubung singkat in point mode;
  - the existing branch arrows (Tag.forward) draw the fault-current direction with no change.
- **Docs:**
  - README: the Hubung singkat section gets a "Satu titik" paragraph and new rows for SC07–SC09 in the findings table. Update the SC06 text.
  - Catatan-Desain: a new section "19. Hubung singkat lengkap (proyek 3, tahap 1)" covering:
    - modules;
    - formulas;
    - the IEC magnitude sum vs the phasor solution for inverters;
    - the direction rule;
    - line split and circuits;
    - neutral earthing;
    - trafo3;
    - the native fallback;
    - limitations (no mutual coupling, inverter-only islands, ip/Ith absent in the fallback).
  - Update §4.8 and §8 where they say trafo3 is unsupported.

- [ ] **Step 1: Write failing tests**
  - `test_penanda_gangguan_skematik`: after a line-point run at pos 50, the canvas scene contains exactly one marker item, whose position is within 2 px of the midpoint of the drawn line.
  - `test_penanda_gangguan_peta`: the same on the map for a routed line: the marker lies on the route polyline at half its length (within 2 px).
  - `test_tombol_panel_properti`: selecting a line, pressing the panel button, gives the study "sc", the mode "point", and `fault_point.id` equal to the line id.
  - `test_tanpa_penanda_di_mode_semua_bus`: all-bus mode gives no marker item.
- [ ] **Step 2:** Run the tests and check they fail.
- [ ] **Step 3:** Implement the marker, the button and the docs.
- [ ] **Step 4:** Run `tests/test_ui_overlay.py tests/test_ui_geomap.py tests/test_ui_studies.py tests/test_ui.py` and check they pass.
- [ ] **Step 5:** Commit: "Penanda titik gangguan di skematik dan peta, tombol panel, dokumentasi".
