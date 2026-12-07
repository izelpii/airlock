import { describeQuery, rerunTarget } from './SavedSearches';

// Reverse image search results kept as saved searches
// (reverseImageSearch-spec.md section 9.5).

test('describeQuery names a search by catalog photo and one by upload', () => {
  expect(describeQuery('similar_to=123')).toBe('photos like #123');
  expect(describeQuery('similar=upload')).toBe('photos like an uploaded picture');
});

test('describeQuery is unchanged for an ordinary search', () => {
  expect(describeQuery('q=beach&type=photo')).toBe('“beach” · photo');
  expect(describeQuery('')).toBe('everything');
});

test('Run again: a photo search reopens the image search, an upload cannot be re-run', () => {
  expect(rerunTarget('similar_to=123')).toBe('/search/image?file=123');
  expect(rerunTarget('similar=upload')).toBeNull();
  expect(rerunTarget('q=beach')).toBe('/search');
});
