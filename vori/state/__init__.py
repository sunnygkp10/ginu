"""The state layer: one queryable model of what vori is doing.
Slices with a single writer each, an event bus with milestone and stream
classes, a snapshotter that persists the present (never the past), and a
relay that feeds clients. Built; the spec is the agreed design.

Nothing in this package may sit on the voice loop's hot paths. Publishing
is enqueue-and-return; reads the frame loop needs stay plain attributes on
the components that own them.
"""
