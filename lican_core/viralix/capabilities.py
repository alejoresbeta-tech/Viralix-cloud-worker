"""Capacidades VIRALIX preparadas para el registro ai.lican_capability_modules (módulo existente youtube_agente).
Se AÑADEN a las 5 actuales (trend_radar, topic_scoring, script_pipeline, video_metrics, youtube_publishing);
no se crea módulo duplicado ni se renombran IDs históricos (yt.73-yt.77)."""
HISTORICAS = ("trend_radar", "topic_scoring", "script_pipeline", "video_metrics", "youtube_publishing")
VIRALIX = (
    "viralix_creative_direction", "viralix_image_generation", "viralix_video_generation", "viralix_character_library",
    "viralix_scenery_library", "viralix_storyboard_shots", "viralix_voice_audio", "viralix_editing_assembly",
    "viralix_audiovisual_qa", "viralix_social_delivery", "viralix_analytics", "viralix_project_versions",
)
DEPARTAMENTOS = dict(zip("ABCDEFGHIJKL", VIRALIX))
