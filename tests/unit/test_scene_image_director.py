"""Scene Image Director (Agent 5.7): dual-channel anti-collapse prompts + shot regeneration."""

from __future__ import annotations

from content_foundry.agents.scene_image_director import SceneImageDirector, composition_signature
from content_foundry.agents.visuals import Visuals
from content_foundry.config import get_settings, reset_settings_cache
from content_foundry.models import Provenance, SceneVisual, VisualPackage, VisualShot


def _settings(monkeypatch, *, enabled: bool = True):
    monkeypatch.setenv("SCENE_IMAGE_DIRECTOR_ENABLED", "true" if enabled else "false")
    reset_settings_cache()
    return get_settings()


def test_composition_signature_captures_the_opening_camera_clause():
    sig = composition_signature(
        "An over-the-shoulder cinematic shot of a professional in a dark home office at twilight, "
        "analyzing two side-by-side screens that glow with abstract colour."
    )
    assert sig.startswith("An over-the-shoulder cinematic shot")
    assert "abstract colour" not in sig
    assert composition_signature("") == ""


def test_compose_dual_passes_bidirectional_window_and_video_metadata(monkeypatch, fakes):
    settings = _settings(monkeypatch)
    llm = fakes.LLM(
        script_json={
            "prompt": "Sharp 35mm wide courtyard frame of engineers walking past concrete pillars.",
            "subject": "engineers walking past pillars",
            "setting": "exterior concrete courtyard",
            "dominant_objects": ["pillars", "walkway"],
            "has_human": True,
        }
    )
    res = SceneImageDirector(settings, llm).compose_dual(
        all_lines=["First line.", "Target spoken claim.", "Following line."],
        target_index=1,
        required_shot_type="wide_environment",
        title="ML Career vs AI Startup",
        description="Expected value math.",
    )
    assert res is not None
    assert "courtyard" in res.prompt
    system = llm.calls[-1]["system"]
    assert "<prev1_context>First line.</prev1_context>" in system
    assert "<current_context>Target spoken claim.</current_context>" in system
    assert "<post1_context>Following line.</post1_context>" in system
    assert "ML Career vs AI Startup" in system
    assert "judge" not in system.lower()


def test_regenerate_shot_images_updates_only_png_shots_via_compose_dual(
    monkeypatch, tmp_path, good_script, fakes
):
    settings = _settings(monkeypatch, enabled=True)
    llm = fakes.LLM(
        script_json={
            "prompt": "Medium 50mm candid shot of an engineer seen from behind at a test bench.",
            "subject": "engineer at test bench",
            "setting": "hardware lab bench",
            "dominant_objects": ["test bench", "oscilloscope"],
            "has_human": True,
        }
    )
    (tmp_path / "assets" / "scenes").mkdir(parents=True, exist_ok=True)
    mp4_file = tmp_path / "assets" / "scenes" / "scene_0_shot_0.mp4"
    png_file = tmp_path / "assets" / "scenes" / "scene_0_shot_1.png"
    mp4_file.write_bytes(b"KEEP_STOCK_MP4")
    png_file.write_bytes(b"OLD_PNG")

    vp = VisualPackage(
        run_id="R",
        thumbnail_path="assets/thumbnail.png",
        thumbnail_text="HOOK",
        captions_path="assets/captions.srt",
        visual_style="clean",
        scenes=[
            SceneVisual(
                scene_index=0,
                kind="broll",
                path="assets/scenes/scene_0_shot_0.mp4",
                source="pexels",
                prompt_or_query="q",
                duration_sec=6.0,
                shots=[
                    VisualShot(
                        path="assets/scenes/scene_0_shot_0.mp4",
                        duration_sec=3.0,
                        source="pexels",
                        query="handshake",
                        visual_type="broll",
                    ),
                    VisualShot(
                        path="assets/scenes/scene_0_shot_1.png",
                        duration_sec=3.0,
                        source="card",
                        query="test bench",
                        prompt="old prompt",
                        visual_type="ai_image",
                    ),
                ],
            )
        ],
        provenance=Provenance(produced_by="test"),
    )
    img_prov = fakes.Image()
    count = Visuals(settings, img_prov, None, llm).regenerate_shot_images(
        good_script, vp, run_root=tmp_path
    )
    assert count == 1
    assert mp4_file.read_bytes() == b"KEEP_STOCK_MP4"  # stock clip untouched
    assert png_file.read_bytes() != b"OLD_PNG"  # PNG regenerated
    assert vp.scenes[0].shots[1].source == "fake-image"
    assert "test bench" in vp.scenes[0].shots[1].prompt
