# Review of the retry change

Text before the first section is a title and is not narration.

## summary
This change makes the retry loop back off. <at>risks</at>The main risk is the retry loop, because it can hide a real outage.

## hunk-1
Here is the first hunk. <at>hunk-1</at>It adds a delay<at>delay</at> between attempts and caps the count. Then the second sentence<at>cap</at> follows, and the third<at>wrap</at> arrives with a flourish.

### A deeper heading is prose
It stays inside this section as prose.

## closing
Nothing else to say.<at>end</at>
