"""Bounded failure evidence for the numbered PDF's guide-map optical reader."""
import re


MAP_CONTEXT_PHASE = 'verify guide context'


class GuideMapOcrTimeout(RuntimeError):
    code = 'guide_map_ocr_timeout'

    def __init__(self, operation, region, page_mode, seconds):
        super().__init__('guide map OCR exceeded its process deadline')
        self.optical = {'operation': operation, 'engine': 'tesseract', 'pageSegmentationMode': int(page_mode),
                        'timeoutSeconds': seconds}
        if region is not None:
            self.optical['region'] = dict(zip(('x', 'y', 'width', 'height'), map(int, region), strict=True))
        self.image = None

    def bind_image(self, page, image_sha, pixels):
        self.image = {'page': page, 'imageSha256': image_sha, 'nativePixels': list(pixels)}

    def evidence(self):
        return {'phase': MAP_CONTEXT_PHASE, 'type': 'TimeoutExpired', 'code': self.code, 'reason': self.code,
                'optical': self.optical, 'mapImage': self.image}

    @classmethod
    def recoverable(cls, error):
        if (error.get('code') != cls.code or error.get('phase') != MAP_CONTEXT_PHASE
                or error.get('type') != 'TimeoutExpired'):
            return False
        image, optical = error.get('mapImage'), error.get('optical')
        return (isinstance(image, dict) and isinstance(optical, dict)
                and re.fullmatch(r'[a-f0-9]{64}', str(image.get('imageSha256', ''))) is not None
                and type(image.get('page')) is int and image['page'] > 0
                and optical.get('engine') == 'tesseract' and optical.get('pageSegmentationMode') in (7, 10, 13)
                and optical.get('operation') in ('read_map_row', 'read_map_coordinate', 'read_map_anchor_caption',
                                                 'read_map_scale', 'read_rock_glyph')
                and type(optical.get('timeoutSeconds')) in (int, float) and 0 < optical['timeoutSeconds'] <= 60)
