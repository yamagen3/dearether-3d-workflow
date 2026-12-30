"""import_dawn_cape.py の検証（UE 不要）。  python3 prototypes/ue5_lite/tests/test_import_dawn_cape.py

モックは UE 5.8 Python API ドキュメントで確認したプロパティ名だけを受け付ける（DOCUMENTED）。
実機での見た目・描画の保証ではない。
"""
import importlib.util
import json
import math
import os
import struct
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "scripts", "import_dawn_cape.py")
PROJECT = os.path.join(HERE, "..", "DawnCapeLite")
FRAMES = 3150

DOCUMENTED = {k: set(v.split()) for k, v in {
    "ExponentialHeightFogComponent": "fog_density fog_height_falloff fog_inscattering_luminance directional_inscattering_luminance "
        "directional_inscattering_exponent directional_inscattering_start_distance sky_atmosphere_ambient_contribution_color_scale "
        "fog_max_opacity start_distance enable_volumetric_fog volumetric_fog_distance volumetric_fog_extinction_scale "
        "volumetric_fog_scattering_distribution",
    "SkyAtmosphereComponent": "multi_scattering_factor height_fog_contribution sky_luminance_factor",
    "CineCameraComponent": "filmback lens_settings focus_settings constrain_aspect_ratio current_focal_length",
    "CameraFilmbackSettings": "sensor_width sensor_height",
    "CameraLensSettings": "min_focal_length max_focal_length min_f_stop max_f_stop squeeze_factor",
    "MoviePipelineOutputSetting": "output_directory file_name_format output_resolution use_custom_frame_rate output_frame_rate "
        "zero_pad_frame_numbers override_existing_output use_custom_playback_range",
    "MoviePipelineAntiAliasingSetting": "spatial_sample_count temporal_sample_count override_anti_aliasing anti_aliasing_method "
        "engine_warm_up_count render_warm_up_count render_warm_up_frames",
    "MoviePipelineCameraSetting": "shutter_timing",
    "MoviePipelineAppleProResOutput": "codec include_audio",
    "MoviePipelineExecutorJob": "job_name map sequence",
    "Material": "two_sided tangent_space_normal used_with_instanced_static_meshes",
    "Texture2D": "srgb compression_settings flip_green_channel",
    "LayerBlendInput": "layer_name blend_type preview_weight const_layer_input const_height_input",
    "AddNewSubobjectParams": "parent_handle new_class blueprint_context",
    "AssetImportTask": "filename destination_path destination_name automated replace_existing save",
    "MaterialExpressionLandscapeLayerBlend": "layers",
    "MaterialExpressionLandscapeLayerCoords": "mapping_scale mapping_rotation mapping_type mapping_pan_u mapping_pan_v custom_uv_type",
    "MaterialExpressionTextureSample": "texture sampler_type sampler_source",
    "MaterialExpressionTextureCoordinate": "coordinate_index u_tiling v_tiling",
    "MaterialExpressionPanner": "speed_x speed_y fractional_part const_coordinate",
    "MaterialExpressionFresnel": "exponent base_reflect_fraction",
    "MaterialExpressionSmoothStep": "const_min const_max const_value",
    "MaterialExpressionPower": "const_exponent",
    "MaterialExpressionClamp": "min_default max_default clamp_mode",
    "MaterialExpressionComponentMask": "r g b a",
    "MaterialExpressionConstant": "r",
    "MaterialExpressionConstant2Vector": "r g",
    "MaterialExpressionConstant3Vector": "constant",
    "MaterialExpressionDesaturation": "luminance_factors",
    "MaterialExpressionTransform": "transform_source_type transform_type",
    "MaterialExpressionMaterialFunctionCall": "material_function",
    "HierarchicalInstancedStaticMeshComponent": "cast_shadow",
    "PointLightComponent": "intensity intensity_units attenuation_radius source_radius cast_shadows volumetric_scattering_intensity",
}.items()}
_PP = ("auto_exposure_method auto_exposure_bias auto_exposure_apply_physical_camera_exposure bloom_intensity film_grain_intensity "
       "motion_blur_amount vignette_intensity tone_curve_amount dynamic_global_illumination_method reflection_method "
       "lumen_scene_lighting_quality lumen_final_gather_quality tonemapping_method").split()
DOCUMENTED["PostProcessSettings"] = set(_PP) | {"override_" + p for p in _PP}

# ノードの入力ピン名（エディタの表示名）。先頭のピンは "" でも接続できる
PINS = {k: v.split() for k, v in {
    "Add": "A B", "Subtract": "A B", "Multiply": "A B", "Divide": "A B", "AppendVector": "A B", "LinearInterpolate": "A B Alpha",
    "SmoothStep": "Min Max Value", "Power": "Base Exp", "Clamp": "Input Min Max", "Desaturation": "Input Fraction",
    "ComponentMask": "Input", "OneMinus": "Input", "Abs": "Input", "Normalize": "VectorInput", "Transform": "Input",
    "TextureSample": "UVs", "Panner": "Coordinate Time Speed", "Fresnel": "ExponentIn BaseReflectFractionIn Normal",
    "MaterialFunctionCall": "WindIntensity WindWeight WindSpeed AdditionalWPO", "Time": "", "WorldPosition": "", "VertexNormalWS": "",
    "PerInstanceRandom": "", "VertexColor": "", "Constant": "", "Constant2Vector": "", "Constant3Vector": "", "TextureCoordinate": "",
    "LandscapeLayerCoords": "",
}.items()}

ENUMS = {
    "TextureCompressionSettings": "TC_DEFAULT TC_NORMALMAP TC_MASKS TC_GRAYSCALE",
    "MaterialSamplerType": "SAMPLERTYPE_COLOR SAMPLERTYPE_NORMAL SAMPLERTYPE_MASKS",
    "SamplerSourceMode": "SSM_FROM_TEXTURE_ASSET SSM_WRAP_WORLD_GROUP_SETTINGS SSM_CLAMP_WORLD_GROUP_SETTINGS",
    "LandscapeLayerBlendType": "LB_WEIGHT_BLEND LB_ALPHA_BLEND LB_HEIGHT_BLEND", "CollisionEnabled": "NO_COLLISION",
    "MaterialVectorCoordTransformSource": "TRANSFORMSOURCE_WORLD", "MaterialVectorCoordTransform": "TRANSFORM_TANGENT",
    "AntiAliasingMethod": "AAM_NONE AAM_TSR", "AutoExposureMethod": "AEM_MANUAL", "TonemappingMethod": "FILMIC STANDARD_ACES",
    "MoviePipelineShutterTiming": "FRAME_OPEN FRAME_CENTER FRAME_CLOSE", "CameraFocusMethod": "DISABLE", "LightUnits": "CANDELAS",
    "MovieSceneKeyInterpolation": "AUTO LINEAR CONSTANT", "MovieSceneTimeUnit": "DISPLAY_RATE", "AppleProResEncoderCodec": "PRO_RES_422HQ",
    "MaterialProperty": "MP_BASE_COLOR MP_ROUGHNESS MP_NORMAL MP_AMBIENT_OCCLUSION MP_SPECULAR MP_WORLD_POSITION_OFFSET", "ComponentMobility": "MOVABLE", "AttachmentRule": "KEEP_WORLD",
    "DynamicGlobalIlluminationMethod": "LUMEN", "ReflectionMethod": "LUMEN",
}


class Obj:
    """UObject の代役。"""

    def __init__(self, *args, **kw):
        self.args, self.props = args, {"tags": []}
        self.__dict__.update(kw)

    def set_editor_property(self, name, value):
        allowed = DOCUMENTED.get(type(self).__name__)
        if allowed is not None and name not in allowed:
            raise Exception(f"ドキュメントにないプロパティ {type(self).__name__}.{name}")
        self.props[name] = value

    def get_editor_property(self, name):
        return self.props[name]

    def get_name(self):
        return self.name


class Vector(Obj):
    def __init__(self, x=0, y=0, z=0):
        super().__init__()
        self.x, self.y, self.z = x, y, z


class Actor(Obj):
    parent = None

    def __init__(self):
        super().__init__()
        self.comps = {}

    def get_component_by_class(self, cls):
        return self.comps.setdefault(cls.__name__, cls())

    def set_actor_label(self, v): self.label = v
    def get_actor_label(self): return self.label
    def set_folder_path(self, v): pass
    def set_actor_scale3d(self, v): self.scale = v
    def set_actor_location(self, v, sweep, teleport): self.location = v
    def attach_to_actor(self, parent, socket, a, b, c, weld): self.parent = parent


class Component(Obj):
    def set_mobility(self, v): self.mobility = v
    def set_light_color(self, *a): self.color = a
    def set_static_mesh(self, v): self.mesh = v
    def set_material(self, i, v): self.material = v
    def set_collision_enabled(self, v): self.collision = v
    def set_cull_distances(self, a, b): self.cull = (a, b)
    def add_instances(self, items, indices, world_space, navigation): self.instances, self.world_space = items, world_space


class StaticMesh(Obj):
    """材質スロットを持つ。set_material はスロットの材質を差し替える。"""

    def __init__(self, name="mesh", slots=()):
        super().__init__()
        self.name = name
        self.props["static_materials"] = []
        for slot, material in slots:
            item = Obj()
            item.props = {"material_slot_name": slot, "imported_material_slot_name": slot, "material_interface": material}
            self.props["static_materials"].append(item)

    def set_material(self, i, v):
        self.props["static_materials"][i].props["material_interface"] = v


class Node(Obj):
    """材質ノード。実機と同じく、存在しないピンへの接続は False になる。"""

    def __init__(self):
        super().__init__()
        self.inputs = {}

    @property
    def kind(self):
        return type(self).__name__[len("MaterialExpression"):]

    def pins(self):
        if self.kind == "LandscapeLayerBlend":
            return [f"Layer {x.props['layer_name']}" for x in self.props.get("layers", ())]
        return PINS[self.kind]

    def set_material_function(self, f):
        self.props["material_function"] = f
        return True


def upstream(node):
    """node 自身と、そこへ流れ込む全ノード。"""
    seen, stack = [], [node]
    while stack:
        n = stack.pop()
        if not any(n is x for x in seen):
            seen.append(n)
            stack += [source for source, _ in n.inputs.values()]
    return seen


def kinds(nodes):
    return {n.kind for n in nodes}


class Channel:
    def __init__(self): self.keys, self.default = [], None
    def add_key(self, time, value, sub, unit, mode): self.keys.append((time.args[0], value, sub, unit, mode))
    def get_num_keys(self): return len(self.keys)
    def set_default(self, v): self.default = v


class Track(Obj):
    def __init__(self, kind, bound):
        super().__init__()
        self.kind, self.bound, self.name = kind, bound, None

    def set_property_name_and_path(self, name, path): self.name = name
    def add_section(self): return self
    def set_range(self, a, b): self.range = (a, b)
    def set_camera_binding_id(self, v): self.camera = v

    def get_all_channels(self):
        if not hasattr(self, "channels"):
            self.channels = [Channel() for _ in range(10 if "Transform" in self.kind.__name__ else 1)]
        return self.channels


class Sequence(Obj):
    def __init__(self):
        super().__init__()
        self.tracks = []

    def set_display_rate(self, r): self.rate = r.args
    def set_playback_start(self, v): self.start = v
    def set_playback_end(self, v): self.end = v
    def get_binding_id(self, b): return b.bound
    def add_track(self, kind): return self._track(kind, None)

    def _track(self, kind, bound):
        self.tracks.append(Track(kind, bound))
        return self.tracks[-1]

    def add_possessable(self, obj):
        return types.SimpleNamespace(bound=obj, add_track=lambda kind: self._track(kind, obj))


class FakeUnreal(types.ModuleType):
    """使われたクラスを名前だけで生成し、アクター・アセット・キューの状態を持つ。"""

    def __init__(self, prores=False):
        super().__init__("unreal")
        self.level, self.assets, self.jobs, self.logs, self.imports, self.rendered = [], {}, [], [], [], []
        self.StaticMesh = StaticMesh
        self.Vector, self.LevelSequence = Vector, Sequence
        self.Rotator = lambda **kw: types.SimpleNamespace(**kw)
        for name, members in ENUMS.items():
            setattr(self, name, types.SimpleNamespace(**{m: f"{name}.{m}" for m in members.split()}))
        self._hidden = set() if prores else {"MoviePipelineAppleProResOutput"}
        fake = self

        class EditorAssetLibrary:
            does_asset_exist = staticmethod(lambda p: p in fake.assets)
            delete_asset = staticmethod(lambda p: fake.assets.pop(p))
            get_metadata_tag = staticmethod(lambda a, tag: a.__dict__.get("meta", {}).get(tag, ""))
            set_metadata_tag = staticmethod(lambda a, tag, v: a.__dict__.setdefault("meta", {}).__setitem__(tag, v))
            save_loaded_asset = staticmethod(lambda a: True)
            list_assets = staticmethod(lambda folder, recursive: [p for p in fake.assets if p.startswith(folder + "/")])

            @staticmethod
            def load_asset(p):
                return fake.assets[p] if p in fake.assets else fake.StaticMesh() if p.startswith("/Engine/") else None

        class Tools:
            def create_asset(self, name, folder, cls, factory):
                asset = fake.assets[f"{folder}/{name}"] = cls()
                asset.name, asset.nodes, asset.outputs = name, [], {}
                return asset

            def import_asset_tasks(self, tasks):
                for t in tasks:
                    path, folder = t.props["filename"], t.props["destination_path"]
                    fake.imports.append(path)
                    stem, ext = os.path.splitext(os.path.basename(path))
                    if ext != ".glb":
                        fake.assets[f"{folder}/{stem}"] = fake.Texture2D()
                        continue
                    with open(path, "rb") as f:
                        gltf = json.loads(f.read(4 + struct.unpack("<I", f.read(16)[12:])[0])[4:])
                    for mesh in gltf["meshes"]:  # 1メッシュ1材質
                        slot = gltf["materials"][mesh["primitives"][0]["material"]]["name"]
                        embedded = fake.Material()
                        embedded.name = slot
                        fake.assets[f"{folder}/{mesh['name']}"] = StaticMesh(mesh["name"], [(slot, embedded)])

        class Materials:
            layout_material_expressions = staticmethod(lambda m: None)
            recompile_material = staticmethod(lambda m: [])
            get_material_expression_input_names = staticmethod(lambda n: n.pins())

            @staticmethod
            def delete_all_material_expressions(mat):
                mat.nodes, mat.outputs = [], {}

            @staticmethod
            def connect_material_property(node, output, prop):
                node.mat.outputs[prop[len("MaterialProperty.MP_"):].lower()] = node
                return True

            @staticmethod
            def connect_material_expressions(source, output, target, pin):
                pins = target.pins()
                if not pins or pin and pin not in pins:
                    return False
                target.inputs[pin or pins[0]] = (source, output)
                return True

            @staticmethod
            def create_material_expression(mat, cls, x, y):
                node = cls()
                node.mat = mat
                mat.nodes.append(node)
                return node

        def spawn(cls, location, rotation):
            a = cls()
            a.location, a.rotation = location, rotation
            fake.level.append(a)
            return a

        def new_level(path):
            fake.assets[path] = Obj()
            return True

        def allocate(cls):
            job = cls()
            job.settings = {}
            job.get_configuration = lambda: types.SimpleNamespace(
                find_or_add_setting_by_class=lambda c: job.settings.setdefault(c.__name__, c()))
            fake.jobs.append(job)
            return job

        subsystems = {
            "EditorActorSubsystem": types.SimpleNamespace(spawn_actor_from_class=spawn, get_all_level_actors=lambda: list(self.level),
                                                          destroy_actor=self.level.remove),
            "LevelEditorSubsystem": types.SimpleNamespace(new_level=new_level, load_level=lambda p: True, save_current_level=lambda: True),
            "MoviePipelineQueueSubsystem": types.SimpleNamespace(
                get_queue=lambda: types.SimpleNamespace(get_jobs=lambda: self.jobs, delete_job=self.jobs.remove, allocate_new_job=allocate),
                render_queue_with_executor=lambda cls: self.rendered.append(cls.__name__)),
        }
        self.get_engine_subsystem = lambda cls: types.SimpleNamespace(
            k2_gather_subobject_data_for_instance=lambda actor: [actor],
            add_new_subobject=lambda q: (q.props["parent_handle"].comps.setdefault(q.props["new_class"].__name__, q.props["new_class"]()), ""))
        self.assets["/Engine/Functions/Engine_MaterialFunctions02/WorldPositionOffset/SimpleGrassWind"] = Obj()
        self.EditorAssetLibrary, self.MaterialEditingLibrary = EditorAssetLibrary, Materials
        self.AssetToolsHelpers = types.SimpleNamespace(get_asset_tools=lambda: Tools())
        self.get_editor_subsystem = lambda cls: subsystems[cls.__name__]
        self.MoviePipelineEditorLibrary = types.SimpleNamespace(export_config_to_asset=lambda *a: self.logs.append(("config",) + a[1:]))
        self.log = lambda s: self.logs.append(("log", s))
        self.log_warning = lambda s: self.logs.append(("warn", s))

    def __getattr__(self, name):
        if name.startswith("__") or name in self.__dict__.get("_hidden", ()) or name == "SequenceTimeUnit":
            raise AttributeError(name)
        actor_names = {"StaticMeshActor", "CineCameraActor", "PointLight", "SpotLight", "DirectionalLight", "SkyLight", "SkyAtmosphere",
                       "ExponentialHeightFog", "PostProcessVolume", "Landscape", "Actor"}
        base = Actor if name in actor_names else Component if name.endswith("Component") \
            else Node if name.startswith("MaterialExpression") else Obj
        if name == "MoviePipelineConsoleVariableSetting":
            made = type(name, (Obj,), {"add_or_update_console_variable": lambda s, n, v: s.props.__setitem__(n, v)})
        else:
            made = type(name, (base,), {})
        setattr(self, name, made)
        return made


def load(fake=None):
    if fake:
        sys.modules["unreal"] = fake
    try:
        spec = importlib.util.spec_from_file_location("import_dawn_cape", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.modules.pop("unreal", None)


class MathTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = load()
        cls.data = cls.m.load_data()
        cls.scene, cls.cam = cls.data["scene"], cls.data["cam"]
        cls.baked = cls.m.bake_camera(cls.scene, cls.cam)

    def test_axes(self):
        self.assertEqual(self.m.to_ue((1, 2, 3)), (100, 300, 200))
        origin = (0, 0, 0)
        for canonical, yaw in (((1, 0, 0), 0), ((0, 0, 1), 90), ((0, 0, -1), -90)):  # 東・南・北
            self.assertAlmostEqual(self.m.look_at(origin, self.m.to_ue(canonical))[1], yaw)
        self.assertAlmostEqual(self.m.look_at(origin, self.m.to_ue((1, 1, 0)))[0], 45)

    def test_model_yaw_faces_compass_bearing(self):
        """モデル前方 -Z を変換 → UE の Yaw 回転 → 期待方位へ向くこと。"""
        for bearing in (0, 53.4, 90, 212, 292):
            fx, fy, _ = self.m.to_ue((0, 0, -1))
            a = math.radians(self.m.yaw_to_ue(bearing))
            got = (fx * math.cos(a) - fy * math.sin(a), fx * math.sin(a) + fy * math.cos(a))
            b = math.radians(bearing)
            want = self.m.to_ue((math.sin(b), 0, -math.cos(b)))
            self.assertAlmostEqual(got[0], want[0])
            self.assertAlmostEqual(got[1], want[1])
            y = math.radians(self.m.direction_yaw(bearing))
            self.assertAlmostEqual(math.cos(y) * 100, want[0])
            self.assertAlmostEqual(math.sin(y) * 100, want[1])

    def test_every_frame_points_at_target(self):
        """ベイク値を逆変換し、参照実装 CameraPath の位置・注視方向・画角へ戻ること（全 3150 フレーム）。"""
        self.assertEqual({len(v) for v in self.baked.values()}, {FRAMES})
        h = self.cam.spec["head_bob"]
        reach = math.hypot(h["lateral_amplitude_m"], h["vertical_amplitude_m"] + h["breathing_amplitude_m"]) * 100
        sensor = self.m.SENSOR_WIDTH_MM / self.cam.spec["aspect"]
        for i in range(FRAMES):
            t = i / 30
            eye, target = self.cam.eye(t), self.cam.target(t)
            self.assertLessEqual(math.dist([self.baked[k][i] for k in "xyz"], self.m.to_ue(eye)), reach + 1e-6)
            p, y = math.radians(self.baked["pitch"][i]), math.radians(self.baked["yaw"][i])
            forward = (math.cos(p) * math.cos(y), math.cos(p) * math.sin(y), math.sin(p))
            want = [b - a for a, b in zip(self.m.to_ue(eye), self.m.to_ue(target))]
            self.assertAlmostEqual(sum(a * b for a, b in zip(forward, want)) / math.hypot(*want), 1.0, places=9)
            fov = 2 * math.degrees(math.atan(sensor / 2 / self.baked["focal_mm"][i]))
            self.assertAlmostEqual(fov, self.cam.sample("fov", t), places=6)

    def test_smoothness(self):
        for k, limit in (("x", 5), ("y", 5), ("z", 3), ("yaw", 0.45), ("pitch", 0.45), ("roll", 0.1)):
            v = self.baked[k]
            self.assertLess(max(abs(b - a) for a, b in zip(v, v[1:])), limit, k)
        self.assertEqual(self.m.unwrap([170, -170, -160, 175]), [170, 190, 200, 175])

    def test_bob_is_lowest_at_landing(self):
        for e in self.cam.spec["footsteps"]["events"][5:100:7]:
            _, up, _ = self.m.head_bob(self.cam, e["t"])
            breath = 0.003 * math.sin(2 * math.pi * e["t"] / 4.6)
            self.assertAlmostEqual(up - breath, -0.02 * self.cam.sample("bob", e["t"]), places=6)

    def test_fog_matches_two_percent_contrast(self):
        for v in (25, 80, 260):
            density = self.m.fog_density(v)
            self.assertAlmostEqual(2 ** (-density / 1000 * v * 100), 0.02, places=4)
        self.assertAlmostEqual(2 ** (-self.m.fog_height_falloff(0.035) / 1000 * 1000), math.exp(-0.35))
        self.assertEqual(self.m.fog_visibility(self.scene, 0), 25)
        self.assertEqual(self.m.fog_visibility(self.scene, 74), 240)
        self.assertEqual(self.m.fog_visibility(self.scene, 105), 220)

    def test_boardwalk(self):
        mark = next(x for x in self.scene["landmarks"] if x["id"] == "boardwalk")
        planks = self.m.boardwalk_planks(mark, self.cam)
        self.assertLess(math.dist(planks[0][0], self.m.to_ue(mark["position"])), 2)
        self.assertAlmostEqual(planks[0][1], mark["yaw_deg"], delta=1)
        gaps = [math.dist(a[0][:2], b[0][:2]) for a, b in zip(planks, planks[1:])]
        self.assertTrue(all(18.9 < g < 19.25 for g in gaps), (min(gaps), max(gaps)))
        end = self.m.to_ue(self.cam.eye(95))
        self.assertAlmostEqual(math.dist(planks[-1][0][:2], end[:2]), 90, delta=20)

    def test_landscape_transform(self):
        info, e = self.data["landscape"], self.data["terrain"]["elevation"]
        z = lambda v: (info["location_cm"][2] + (v - 32768) / 128 * info["scale"][2]) / 100
        self.assertAlmostEqual(z(0), e["min_m"], places=2)
        self.assertAlmostEqual(z(65535), e["max_m"], places=2)
        self.assertAlmostEqual(info["scale"][0] * 1008, 24000)

    def test_light_animation_range(self):
        for m in self.scene["landmarks"]:
            if "light" in m:
                levels = [self.m.light_level(m, i / 30) for i in range(FRAMES)]
                self.assertGreaterEqual(min(levels), 1 - m["light"]["animation"]["depth"] - 1e-9)
                self.assertLessEqual(max(levels), 1 + 1e-9)

    def test_project_files(self):
        with open(os.path.join(PROJECT, "DawnCapeLite.uproject"), encoding="utf-8") as f:
            project = json.load(f)
        on = {p["Name"] for p in project["Plugins"] if p["Enabled"]}
        self.assertLessEqual({"PythonScriptPlugin", "EditorScriptingUtilities", "SequencerScripting", "MovieRenderPipeline"}, on)


class BuildTest(unittest.TestCase):
    """モック UE の上で build() を最後まで走らせる。"""

    @classmethod
    def setUpClass(cls):
        cls.u = FakeUnreal()
        cls.m = load(cls.u)
        cls.first = cls.m.build()
        cls.first_warnings = list(cls.m._warnings)
        cls.first_labels = sorted(a.label for a in cls.u.level)
        land = cls.u.Landscape()  # 手作業の取り込みに相当
        land.label = "Landscape"
        land.get_actor_bounds = lambda only: (Vector(), Vector(12000, 12000, 1500))
        cls.u.level.append(land)
        cls.second = cls.m.build(render=True)
        cls.land = land
        cls.seq = cls.u.assets["/Game/DawnCape/Cinematics/LS_DawnCape"]

    def track(self, bound_type, name=None, kind=None):
        return [t for t in self.seq.tracks if t.bound is not None and type(t.bound).__name__ == bound_type
                and (name is None or t.name == name) and (kind is None or t.kind.__name__ == kind)]

    def test_guides_manual_landscape_then_finishes(self):
        self.assertFalse(self.first)
        self.assertEqual(len(self.first_warnings), 1, self.first_warnings)
        self.assertIn("heightmap_ue5_1009_16bit.png", self.first_warnings[0])
        self.assertTrue(self.second)
        self.assertEqual(self.m._warnings, [])  # 未確認のプロパティ名があればここで落ちる
        self.assertEqual((self.land.location.x, self.land.location.y, self.land.location.z), (-12000, -12000, 1500))
        self.assertAlmostEqual(self.land.scale.z, 8.203125)
        self.assertIs(self.land.props["landscape_material"], self.u.assets["/Game/DawnCape/Materials/M_DawnCape_Landscape"])

    def test_rerun_is_idempotent(self):
        self.assertEqual(self.first_labels, sorted(a.label for a in self.u.level if a is not self.land))
        self.assertEqual(len(self.u.jobs), 1)

    def test_camera_keys(self):
        track, = self.track("CineCameraActor")
        self.assertEqual(track.range, (0, FRAMES))
        baked = self.m.bake_camera(*(self.m.load_data()[k] for k in ("scene", "cam")))
        for channel, name in zip(track.channels, ("x", "y", "z", "roll", "pitch", "yaw")):
            self.assertEqual([k[0] for k in channel.keys], list(range(FRAMES)))
            self.assertEqual([k[1] for k in channel.keys], baked[name])
            self.assertEqual({k[2:] for k in channel.keys}, {(0.0, "MovieSceneTimeUnit.DISPLAY_RATE", "MovieSceneKeyInterpolation.LINEAR")})
        self.assertEqual(len(self.track("CineCameraComponent", "CurrentFocalLength")[0].channels[0].keys), FRAMES)
        self.assertEqual(len(self.track("ExponentialHeightFogComponent", "FogDensity")[0].channels[0].keys), FRAMES)
        self.assertEqual((self.seq.rate, self.seq.start, self.seq.end), ((30, 1), 0, FRAMES))
        cut = next(t for t in self.seq.tracks if t.kind.__name__ == "MovieSceneCameraCutTrack")
        self.assertEqual((type(cut.camera).__name__, cut.range), ("CineCameraActor", (0, FRAMES)))

    def test_landmarks_and_lights(self):
        labels = {a.label: a for a in self.u.level}
        for name in ("lighthouse", "rotten_boat", "cairn_a", "cairn_b", "cove_light_05", "boardwalk_000"):
            self.assertIn("DawnCape_" + name, labels)
        house = labels["DawnCape_lighthouse"]
        self.assertEqual((house.location.x, house.location.y, house.location.z), (5100, -9300, 1300))
        self.assertEqual(len(self.track("PointLightComponent", "Intensity")), 6)
        self.assertIs(labels["DawnCape_cove_light_01_Light"].parent, labels["DawnCape_cove_light_01"])
        self.assertIs(labels["DawnCape_lighthouse_part1"].parent, house)

    def test_render_queue(self):
        s = self.u.jobs[0].settings
        self.assertIn("MoviePipelineImageSequenceOutput_EXR", s)
        out, aa = s["MoviePipelineOutputSetting"].props, s["MoviePipelineAntiAliasingSetting"].props
        self.assertEqual((out["output_resolution"].args, out["output_frame_rate"].args), ((1920, 1080), (30, 1)))
        self.assertEqual((aa["spatial_sample_count"], aa["temporal_sample_count"]), (1, 8))
        self.assertEqual(self.u.rendered, ["MoviePipelinePIEExecutor"])

    def test_prores_falls_back_only_when_missing(self):
        for available, expected in ((False, "MoviePipelineImageSequenceOutput_EXR"), (True, "MoviePipelineAppleProResOutput")):
            u = FakeUnreal(prores=available)
            m = load(u)
            m.build_render_queue(m.load_data()["scene"], "/Game/M", "/Game/S", "prores", 4)
            self.assertIn(expected, u.jobs[0].settings)

    # ---------------------------------------------------------------- CC0 PBR・海面・草

    def material(self, name):
        return self.u.assets[f"/Game/DawnCape/Materials/{name}"]

    def test_pbr_textures_are_imported_with_correct_settings(self):
        manifest = self.m.load_data()["manifest"]
        self.assertEqual(set(manifest["materials"]), {"wet_rock", "damp_grass_soil", "wet_gravel", "weathered_wood", "lighthouse_plaster", "cairn_stone"})
        want = {  # 仕様を直接書く（スクリプト側の表を写さない）
            "albedo": (True, "TC_DEFAULT", False), "normal_gl": (False, "TC_NORMALMAP", True), "roughness": (False, "TC_MASKS", False),
            "ao": (False, "TC_MASKS", False), "displacement": (False, "TC_GRAYSCALE", False)}
        for material_id in manifest["materials"]:
            for kind, (srgb, compression, flip) in want.items():
                p = self.u.assets[f"/Game/DawnCape/Textures/{material_id}/{kind}"].props
                self.assertEqual((p["srgb"], p["compression_settings"], p["flip_green_channel"]),
                                 (srgb, "TextureCompressionSettings." + compression, flip), (material_id, kind))
        waves = self.u.assets["/Game/DawnCape/Textures/water/water_waves_normal"].props
        self.assertFalse(waves["flip_green_channel"])  # UE の軸で生成済み

    def test_unchanged_textures_are_not_reimported(self):
        """build() は2回走っているが、テクスチャ 30 + 2 枚の取り込みは1回だけ。"""
        images = [p for p in self.u.imports if not p.endswith(".glb")]
        self.assertEqual((len(images), len(set(images))), (32, 32))

    def test_missing_texture_file_stops_early(self):
        manifest = {"materials": {"x": {"maps": {"albedo": {"path": "x/none.jpg", "sha256": ""}}}}}
        with self.assertRaises(FileNotFoundError):
            self.m.texture_sources(manifest)

    def test_landscape_blends_four_pbr_layers(self):
        mat, data = self.material("M_DawnCape_Landscape"), self.m.load_data()
        self.assertEqual(set(mat.outputs), {"base_color", "normal", "roughness", "ambient_occlusion"})
        layers, maps = ["damp_grass_soil", "weathered_wood", "wet_gravel", "wet_rock"], {"base_color": "albedo", "normal": "normal_gl", "roughness": "roughness", "ambient_occlusion": "ao"}
        for channel, node in mat.outputs.items():
            blend, = [n for n in upstream(node) if n.kind == "LandscapeLayerBlend"]
            self.assertEqual(sorted(blend.inputs), ["Layer " + x for x in layers])
            self.assertEqual({x.props["blend_type"] for x in blend.props["layers"]}, {"LandscapeLayerBlendType.LB_WEIGHT_BLEND"})
            for name in layers:
                samples = [n for n in upstream(blend.inputs["Layer " + name][0]) if n.kind == "TextureSample"]
                self.assertEqual([n.props["texture"] for n in samples], [self.u.assets[f"/Game/DawnCape/Textures/{name}/{maps[channel]}"]])
                coords = samples[0].inputs["UVs"][0]
                self.assertEqual(coords.kind, "LandscapeLayerCoords")  # 頂点間隔の単位 → 実寸へ戻すと tiling_m
                self.assertAlmostEqual(coords.props["mapping_scale"] * data["landscape"]["scale"][0] / 100, data["manifest"]["materials"][name]["tiling_m"])
        samples = [n for n in mat.nodes if n.kind == "TextureSample"]
        self.assertEqual({n.props["sampler_source"] for n in samples}, {"SamplerSourceMode.SSM_WRAP_WORLD_GROUP_SETTINGS"})  # 上限 16 の回避

    def test_steep_slopes_turn_to_rock(self):
        for channel, node in self.material("M_DawnCape_Landscape").outputs.items():
            final = node if node.kind == "LinearInterpolate" else node.inputs["Input"][0]
            self.assertEqual(final.inputs["A"][0].kind, "LandscapeLayerBlend", channel)
            self.assertLessEqual({"VertexNormalWS", "SmoothStep", "OneMinus"}, kinds(upstream(final.inputs["Alpha"][0])))
            rock = {id(n.props["texture"]) for n in upstream(final.inputs["B"][0]) if n.kind == "TextureSample"}
            self.assertEqual(len(rock), 1)
            self.assertLessEqual(rock, {id(a) for p, a in self.u.assets.items() if "/Textures/wet_rock/" in p})
        self.assertIn("Transform", kinds(upstream(self.material("M_DawnCape_Landscape").outputs["normal"])))

    def test_materials_are_rebuilt_in_place(self):
        """2回目の build() で材質アセットを消さず、ノードも二重にしないこと。"""
        u = FakeUnreal()
        m = load(u)
        m.build(grass=False)
        before = {p: (a, len(a.nodes)) for p, a in u.assets.items() if "/Materials/M_" in p}
        m.build(grass=False)
        self.assertEqual(len(before), 5)
        for path, (asset, count) in before.items():
            self.assertIs(u.assets[path], asset)
            self.assertEqual(len(asset.nodes), count, path)

    def test_landmark_slots_use_pbr_materials(self):
        want = {"lighthouse": {"lighthouse_plaster", "cairn_stone"}, "cairn": {"cairn_stone"}, "rotten_boat": {"weathered_wood"},
                "boardwalk_plank": {"weathered_wood"}, "lantern": set(), "paper_boat": set()}
        for name, ids in want.items():
            got = set()
            for path, mesh in self.u.assets.items():
                if path.startswith(f"/Game/DawnCape/Assets/{name}/"):
                    slot, = mesh.props["static_materials"]
                    slot_name, used = slot.props["material_slot_name"], slot.props["material_interface"]
                    if used.name.startswith("M_DawnCape_"):
                        self.assertIs(used, self.material(f"M_DawnCape_{slot_name}"))
                        got.add(slot_name)
                    else:
                        self.assertEqual(used.name, slot_name)  # door_wood や wood は .glb の材質のまま
            self.assertEqual(got, ids, name)
        for material_id in ("weathered_wood", "lighthouse_plaster", "cairn_stone"):
            mat = self.material(f"M_DawnCape_{material_id}")
            self.assertEqual(set(mat.outputs), {"base_color", "normal", "roughness", "ambient_occlusion"})
            uv, = [n for n in mat.nodes if n.kind == "TextureCoordinate"]
            self.assertEqual((uv.props["u_tiling"], uv.props["v_tiling"]), (1.0, 1.0))
            textures = {id(n.props["texture"]) for n in mat.nodes if n.kind == "TextureSample"}
            self.assertEqual(textures, {id(self.u.assets[f"/Game/DawnCape/Textures/{material_id}/{k}"]) for k in ("albedo", "normal_gl", "roughness", "ao")})

    def test_slot_matching(self):
        ids = ("weathered_wood", "lighthouse_plaster", "cairn_stone")
        self.assertEqual(self.m.match_material(["None", "MI_cairn_stone_1"], ids), "cairn_stone")
        self.assertIsNone(self.m.match_material(["door_wood", "wood", ""], ids))

    def test_missing_slot_is_reported(self):
        del self.m._warnings[:]
        self.m.assign_materials("x", [StaticMesh("x", [("Slot0", None)])], {"materials": [{"name": "cairn_stone"}]}, {"cairn_stone": Obj()})
        self.assertIn("cairn_stone", self.m._warnings.pop())

    def test_unknown_pin_is_reported(self):
        u = FakeUnreal()
        m = load(u)
        m.Graph("M_Test").node("Add", {"Nope": 1.0})
        self.assertIn("Nope", m._warnings[0])

    def test_small_cairn_is_scaled_to_spec(self):
        s = {a.label: a for a in self.u.level}["DawnCape_cairn_b"].scale
        for got, want in zip((s.x, s.y, s.z), (0.7 / 0.9, 0.7 / 0.9, 0.9 / 1.3)):
            self.assertAlmostEqual(got, want)

    def test_water_waves_fresnel_and_depth_color(self):
        mat, water = self.material("M_DawnCape_Water"), self.m.load_data()["scene"]["water"]
        self.assertFalse(mat.props["tangent_space_normal"])
        panners = [n for n in upstream(mat.outputs["normal"]) if n.kind == "Panner"]
        self.assertEqual(len(panners), 2)
        headings = []
        for p in panners:
            self.assertEqual(p.inputs["Time"][0].kind, "Time")
            tile = p.inputs["Coordinate"][0].inputs["B"][0].props["r"] / 100
            headings.append((math.degrees(math.atan2(-p.props["speed_x"], p.props["speed_y"])) % 360, math.hypot(p.props["speed_x"], p.props["speed_y"]) * tile, tile))
        (_, speed, tile), = [h for h in headings if abs(h[0] - water["wave_direction_deg"]) < 1e-6]
        self.assertAlmostEqual(speed, water["wave_speed_mps"])
        self.assertAlmostEqual(tile, water["wave_length_m"] * 3)
        self.assertEqual(len({round(h[0]) for h in headings}), 2)
        body = upstream(mat.outputs["base_color"])
        self.assertIn("Fresnel", kinds(body))
        colors = [n.props["constant"].args[:3] for n in body if n.kind == "Constant3Vector"]
        for key in ("deep_color", "shallow_color"):
            self.assertIn(self.m.srgb_to_linear(water[key]), colors)
        self.assertEqual(mat.outputs["roughness"].props["r"], water["roughness"])

    def test_support_textures(self):
        """波の画像の主成分が wave_direction_deg を向き、浅さマスクが陸で明るく沖で 0 になること。"""
        spec = importlib.util.spec_from_file_location("make_support_assets", os.path.join(HERE, "..", "scripts", "make_support_assets.py"))
        make = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(make)
        self.assertEqual(make.WAVE_TILE_WAVES, self.m.WAVE_TILE_WAVES)
        scene = self.m.load_data()["scene"]
        kx, ky, _, _ = make.wave_vectors(scene["water"]["wave_direction_deg"])[0]
        self.assertAlmostEqual(math.degrees(math.atan2(kx, -ky)), scene["water"]["wave_direction_deg"], delta=3)
        names = ("water_waves_normal.png", "water_shallow_mask.png", "grass_tuft.glb")
        
        def read(folder):
            out = []
            for n in names:
                with open(os.path.join(folder, n), "rb") as f:
                    out.append(f.read())
            return out

        committed = read(self.m.ASSET_DIR)
        with tempfile.TemporaryDirectory() as make.OUT_DIR:  # 再生成しても同じファイルになる
            make.make_waves(scene), make.make_shallow_mask(scene), make.make_grass()
            self.assertEqual(read(make.OUT_DIR), committed)
        w, h, _, v = self.m.read_gray_png(os.path.join(self.m.ASSET_DIR, names[1]))

        def at(x, z): return v[int((z / 240 + 0.5) * h) * w + int((x / 240 + 0.5) * w)]
        self.assertGreater(at(-20, 20), 250)
        self.assertLess(at(30, -50), 40)
        self.assertEqual({v[i] for i in range(w)}, {0})

    def test_grass_material_sways(self):
        mat = self.material("M_DawnCape_Grass")
        self.assertTrue(mat.props["two_sided"] and mat.props["used_with_instanced_static_meshes"])
        wind = mat.outputs["world_position_offset"]
        self.assertEqual(wind.kind, "MaterialFunctionCall")
        self.assertIs(wind.props["material_function"], self.u.assets[self.m.WIND_FUNCTION])
        self.assertLessEqual({"WindIntensity", "WindWeight", "WindSpeed"}, set(wind.inputs))
        self.assertIn("TextureCoordinate", kinds(upstream(wind.inputs["WindWeight"][0])))  # 根元は動かない

    def test_grass_instances(self):
        actor, = [a for a in self.u.level if a.label == "DawnCape_Grass"]
        comp = actor.comps["HierarchicalInstancedStaticMeshComponent"]
        self.assertTrue(comp.world_space)
        self.assertFalse(comp.props["cast_shadow"])
        data = self.m.load_data()
        items = self.m.grass_instances(data)
        self.assertEqual(len(comp.instances), len(items))
        self.assertTrue(3000 < len(items) <= self.m.LOOK["grass_max"], len(items))
        cam, info = data["cam"], data["landscape"]
        n, _, _, soil = self.m.read_gray_png(os.path.join(self.m.ASSET_DIR, "weight_damp_grass_soil.png"))
        route = [(cam.sample("x", t), cam.sample("z", t), cam.sample("ground_y", t), t) for t in range(106)]
        near = 0
        for (x, y, z), _, _, tall in items:
            c, r = round((x - info["location_cm"][0]) / info["scale"][0]), round((y - info["location_cm"][1]) / info["scale"][1])
            self.assertGreaterEqual(max(soil[(r + i) * n + c + j] for i in (-1, 0, 1) for j in (-1, 0, 1)), 128)
            self.assertLess(tall, 1)
            d, ground, t = min((math.hypot(x / 100 - px, y / 100 - pz), gy, t) for px, pz, gy, t in route)
            self.assertLess(d, self.m.LOOK["grass_reach_m"] + 1)
            if d < 1 and 28 < t < 50:  # 尾根の歩行面と同じ高さに生えている
                near += 1
                self.assertAlmostEqual(z / 100, ground, delta=0.6)
        self.assertGreater(near, 20)

    def test_no_grass_option(self):
        u = FakeUnreal()
        m = load(u)
        m.build(grass=False)
        self.assertNotIn("DawnCape_Grass", [a.label for a in u.level])
        calls, argv = [], sys.argv
        m.build = lambda *a: calls.append(a)
        try:
            for sys.argv in (["x"], ["x", "--no-grass"]):
                m.main()
        finally:
            sys.argv = argv
        self.assertEqual([c[3] for c in calls], [True, False])


if __name__ == "__main__":
    unittest.main()
