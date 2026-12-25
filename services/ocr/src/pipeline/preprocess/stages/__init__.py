"""Built-in preprocessing stages. Importing this package registers all default stages."""
from pipeline.preprocess.stages import borders, denoise, enhance, geometry, lighting, perspective, quality_gate

__all__ = ["borders", "denoise", "enhance", "geometry", "lighting", "perspective", "quality_gate"]
