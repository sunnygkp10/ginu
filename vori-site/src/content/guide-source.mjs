import {readFileSync} from 'node:fs'
const source=readFileSync(new URL('../../../docs/info-panel-copy.md',import.meta.url),'utf8')
// The app's copy file has spelt the area separator both ways ("Extensions — Surfaces"
// and "Extensions · Surfaces"). The guide names a panel one way and accepts either,
// so a punctuation edit on the app side cannot break the website build.
const separators=/\s[—·]\s/g
export function panelBody(name,text=source) {
 const wanted=name.replace(separators,' — ')
 const section=text.split(/\n## (?=\S)/).slice(1).find(part=>part.split('\n')[0].trim().replace(separators,' — ')===wanted)
 const body=section?.match(/\*\*Body:\*\*\s*\n\n([\s\S]*?)\n\n---/)
 if(!body)throw new Error(`Guide source missing info panel: ${name}`)
 return body[1].trim()
}
export function validatePanelSources(articles) { for(const article of articles)for(const name of article.panels)panelBody(name) }
