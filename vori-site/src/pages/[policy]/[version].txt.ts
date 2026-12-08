import { legalDocuments, legalText } from '../../lib/legal.mjs'
export function getStaticPaths() { return legalDocuments.map(doc=>({params:{policy:doc.kind,version:`v${doc.version}`},props:{document:doc}})) }
export function GET({props}) { return new Response(legalText(props.document),{headers:{'Content-Type':'text/plain; charset=utf-8'}}) }
