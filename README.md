# EZ CAM

**The part is the interface.**

EZ CAM is an experimental, local-first CNC machining workbench built to make CAM setup as straightforward as EZ-FEA: **open STEP, confirm stock and datum, choose a cutter, build a path and see what it does**. Complex geometry and verification belong behind the screen, not in forty-seven dialogs.

**Status: v0.1, a working facing-path preview, NOT production CAM.** There is no claim of a fully autonomous machining engine, real material-removal simulation, safe controller postprocessor or connected BEAN assistant yet. Toolpath TXT export is intentionally marked review-only. Do not run it on any CNC controller.

## Free browser workbench (GitHub Pages)

**Expected public URL (after one-time Pages activation):** https://danieloculus0-bot.github.io/EZ-CAM/

This static site is staged for publication from `web/` by `.github/workflows/pages.yml` only after JavaScript checks and deterministic synthetic tests pass. **One-time prerequisite:** In GitHub, open this repository's **Settings > Pages > Build and deployment > Source**, select **GitHub Actions**, then rerun **Verify and publish EZ CAM browser lab** from the Actions tab. The repository's workflow token cannot create the Pages site itself. Every push affecting the browser workbench triggers verification and deployment automatically. The desktop Python application is independent and still needed for actual local STEP import; the browser only uses fictional stock.

The public workbench includes:
- Seven **generic, unconfigured** manufacturer profiles: Bystronic and Accurpress for press brakes; Hurco, Fadal and Doosan for 3-axis milling; HK and TRUMPF for laser cutting. These are brand categories, **not** validated equipment models, company assets, or controller settings.
- **Free editable tool inference for milling** from illustrative material assumptions: generic cutter diameter, flute count, RPM, XY feed, plunge feed, stepover and stepdown. The formula and inputs are disclosed. Material choices include 6061 and 5052 aluminum, 1018 mild steel, 304 stainless, acetal, plus hot rolled (HR), pickled and oiled (HRPO/P&O), and cold rolled (CRS) steel. The last three are process/surface categories, **not identified grades**, and intentionally reuse an explicitly disclosed generic 1018-like starting assumption until grade confirmation. Common shorthand resolves to the same canonical profiles. This is a deterministic rule-based demonstration, **not a connected BEAN agent** or actual shop cutting-data recommendation.
- A mathematically generated fictional facing path with top-view playback, assumed rapid/cut travel and a single-operation time/cost estimate.
- Laser cutting **manual-assumption** time estimation; press-brake cycle-time estimating is now **directly combined with real 2D section kinematics** inside the same EZ CAM workbench. The bend count is derived from the modeled section, not entered independently.
- Integrated Bystronic/Accurpress press-brake mode on the [main EZ CAM page](web/index.html): edit a synthetic flat section, simulate bend-by-bend geometry, detect sampled self-contact or optional 2D obstructions, compare candidate bend orders, scrub or replay frames in the **same canvas as milling**, and download one review-only estimate with bend simulation evidence. The [full-screen brake view](web/brake-lab.html) remains available but is no longer required. This is *not* BySoft-level 3D machine/press simulation.
- A downloadable, expressly **unverified** estimate JSON for a future Axiom adapter, plus facing-path **review-only** text. Axiom does not yet consume the estimate contract.

**Product direction:** Basic estimating and editable tool inference remain free. A future premium module may save or send real machine programs, but only after verified postprocessors, model-specific machine setup, stock and fixture simulation, and explicit operator review. No premium machine execution or live equipment control exists today.

## PDF-to-production contracts (v0.2)

EZ CAM is the manufacturing-method stage of the Axiom thread: EZ CAD supplies geometry, EZ CAM decides how to make it, EZ Methods routes it, EZstimate costs it, Axiom runs it and BEAN evaluates it. Plans are emitted as `ezcam.process_plan.v1`, hash-linked to the drawing and geometry, with all nine CAM capability slots (feature recognition through machine feedback) declared at their honest current maturity. Every plan is `review_required`; none is released for production.

```powershell
py -m ezcam.agent --capabilities
'{"version":1,"operation":"capability_status"}' | py -m ezcam.agent
```

Architecture, contracts and the CAM maturity roadmap: [docs/PDF_TO_PRODUCTION.md](docs/PDF_TO_PRODUCTION.md).

## Brake simulation preview

On the [EZ CAM main browser workbench](https://danieloculus0-bot.github.io/EZ-CAM/), choose Bystronic or Accurpress to access the embedded section simulator, sequence search, shared estimate and bend playback without leaving the page. The standalone [brake simulation lab](https://danieloculus0-bot.github.io/EZ-CAM/brake-lab.html) is still available for a dedicated large view. It builds on the Bystronic/Accurpress process-family choices already in EZ CAM; those are unconfigured brand labels, not actual equipment models. [Scope, assumptions and next milestones](docs/BRAKE_SIMULATION.md).

## Run it on Windows

Use PowerShell in the cloned repository:

```powershell
py -m pip install -e ".[step]"
py -m ezcam
```

The GUI uses Python's included `tkinter`. STEP import requires the optional `gmsh` package; the fully fictional demo and path planner work without it. If you are experimenting without CAD import, `py -m ezcam` is sufficient on a Python installation with Tk.

## What works now

- **One-screen desktop:** dark workbench, `OPEN STEP MODEL`, fictional demo, stock dimensions, G54 origin (front-left or stock centre), raw-stock-top Z0 and basic tool settings.
- **Actual STEP inspection:** uses OpenCASCADE via Gmsh. Reads a *single closed 3D STEP solid*, identifies bounds and upper horizontal faces, retains source SHA-256 and projects CAD surface triangles. It is not a full 3D CAD viewer yet.
- **Real deterministic facing geometry:** selected flat end mill, adjustable stepover, stepdown, feeds and clearance. Plans depth levels and stock-covering serpentine cutter-centre passes with entry beyond the stock edge.
- **Interactive toolpath preview:** view the stock, projected part, cutter circle and all XY paths, scrub or replay the sequence.
- **Export:** structured preview JSON or generic G-code-like review TXT. This intentionally does not qualify as a machine-safe output and will not produce a `.nc` file.
- **Source freshness guard:** refuses to build/export if the imported STEP changes after it was opened.
- **Tests:** deterministic planning and G-code guards; native integration cases generate their own entirely fictional STEP files in Gmsh.

## Quick trial

Run the app and press **BUILD FACING PATH** using the fictional plate already loaded. Change cutter diameter or stock dimensions, build again and scrub the path. Then choose **OPEN STEP MODEL** to inspect your own local single-part STEP file. The part file stays local; the program does not upload it.

## Scope and safety

This initial facing operation assumes a 3-axis mill, flat raw stock in XY, one face-up solid and an externally defined safe setup. It does **not** verify fixtures, cutters, holders, controller dialect, feeds and speeds against the actual material, machine travels, remaining stock or tool collisions. Its 2D preview is not stock simulation. **Do not use it to execute a machining operation.**

The application's GUI, geometry adapter, planner and export are separated intentionally so a verified machining engine can replace individual pieces without redesigning the simple interface.

**Drilling and rigid tapping (experimental):** `plan_holes` turns an operator-located hole pattern, operator cutting data and a drawing-stated thread into review-required drill (G81, or G83 peck past 3 x diameter) and rigid-tap (G84, feed = RPM x pitch) operations, with breakout, edge-distance, overlap and thread-engagement checks and a review-only listing. EZ CAM never assumes a thread or cutting data.

The next critical implementation is true CAD-face selection and swept-tool stock simulation, followed by pocket/profile operations and controller-specific posting. The longer-term goal is BEAN-powered evidence-backed machining advice and optional Axiom capacity/tooling integration. See [the build plan](docs/PLAN.md) for the implementation sequence and strict confidentiality rules.

## Tests

```powershell
py -m unittest discover -s tests -v
```

CI runs on Windows and Linux with the Gmsh extra to exercise the synthetic STEP round trip. No proprietary machining files or business data are shipped.

## Related codebases

- [EZ-FEA](https://github.com/danieloculus0-bot/EZ-FEA) for CAD/OCC interface patterns.
- [BEAN](https://github.com/danieloculus0-bot/BEAN) for future judgment and evidence-linked assistance.
- [Axiom](https://github.com/danieloculus0-bot/Axiom_Beta) for potential local-first manufacturing context.

Those systems are **not connected to this first commit**.
