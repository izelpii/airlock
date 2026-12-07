// ─── AI face tags: shared labels (ai-face-tags-spec.md) ──────────────────────
// A human tag is ground truth; an AI tag is a good guess, kept apart and drawn
// apart: a dashed box, "AI" and the measured confidence.

export const AI_TAG_MODES = [
  ['off', 'Off'],
  ['shadow', 'Check first (made, but only shown for checking)'],
  ['on', 'On'],
];

export const AI_TAGS_HELP = 'AI tags are the model’s best guess, kept apart from your tags. '
  + 'They never teach the model; only a tag you give, or a guess you confirm, does.';

// The measured precision, rounded DOWN to a whole percent and never above 99
// (spec 5.3): "AI 98%". No measurement: just "AI".
export const aiConfidence = (confidence) => {
  if (confidence == null) return 'AI';
  return `AI ${Math.min(99, Math.floor(confidence * 100))}%`;
};

// The label on a face that has only an AI tag: "Ana? · AI 98%".
export const aiLabel = (aiTag) => `${aiTag.person_name}? · ${aiConfidence(aiTag.confidence)}`;
