// Local design data only. publishedReleases gates this on BOTH Astro DEV and
// VORI_RELEASE_PREVIEW=1; even a production build with that flag sees none of it.
const build = platform => ({
 url:`https://example.invalid/design-only/${platform}`,
 sha256:platform==='mac'?'a1'.repeat(32):'b2'.repeat(32),
 size_bytes:84500000,
 min_os:platform==='mac'?'14.0':'11',
 hardware:platform==='mac'?'Apple silicon':'x86-64',
})
export default [
 {version:'99.0.0-preview.2',released:'2026-09-20',notes:'design-only',platforms:{mac:build('mac'),windows:build('windows')},designFixture:true,previewNotes:'# Design fixture\n\nThis unpublished entry exists only to review the release layout locally.\n\n- A longer change description tests the reading measure and wrapping in a release with multiple platform builds.\n- A second change tests the list rhythm.'},
 {version:'99.0.0-preview.1',released:'2026-09-18',notes:'design-only',platforms:{mac:build('mac')},designFixture:true,previewNotes:'# Earlier design fixture\n\nThis second unpublished entry tests the populated release index. It is not a real build.'},
]
