import {afterEach,it,expect,vi} from 'vitest'
import {render,screen,fireEvent,waitFor,cleanup} from '@testing-library/react'
import RagChatPanel from '../components/RagChatPanel'
const repo={id:'r',full_name:'acme/atlas',status:'ready',embedding_status:'ready',embedded_units_count:2}
const json=(v:unknown)=>new Response(JSON.stringify(v))
afterEach(()=>{cleanup();vi.unstubAllGlobals()})
function setup(stream:()=>Response,onSource=vi.fn()){
 const fetcher=vi.fn(async(url:RequestInfo|URL)=>String(url).endsWith('/repositories')?json([repo]):String(url).endsWith('/stream')?stream():json([]))
 vi.stubGlobal('fetch',fetcher);render(<RagChatPanel onSource={onSource}/>)
 return fetcher
}
async function compose(){await waitFor(()=>expect((screen.getByLabelText('Target Repository:') as HTMLSelectElement).value).toBe('r'));const el=screen.getByLabelText('Message');fireEvent.change(el,{target:{value:'Explain entry'}});return el}
it('marks premature EOF as interrupted and restores the question for an explicit retry',async()=>{
 setup(()=>new Response('event: token\r\ndata: {"token":"Partial response"}\r\n\r\n'))
 const el=await compose();fireEvent.submit(el.closest('form')!)
 await screen.findByText(/Response interrupted before completion/)
 expect((screen.getByLabelText('Message') as HTMLTextAreaElement).value).toBe('Explain entry')
 expect(screen.getByText('Partial response')).toBeTruthy()
})
it('stops an active stream without accepting later output',async()=>{
 let controller!:ReadableStreamDefaultController<Uint8Array>
 let cancelled=false
 setup(()=>new Response(new ReadableStream({start(c){controller=c;c.enqueue(new TextEncoder().encode('event: token\ndata: {"token":"Partial text"}\n\n'))},cancel(){cancelled=true}})))
 const el=await compose();fireEvent.submit(el.closest('form')!)
 await screen.findByText('Partial text')
 fireEvent.click(screen.getByText('Stop Generation'))
 expect(cancelled).toBe(true)
 expect(screen.queryByText('Stop Generation')).toBeNull()
 expect(controller.desiredSize).toBe(0)
 expect(screen.getByText(/Partial text may be incomplete/)).toBeTruthy()
})
it('preserves citations and opens the reference with its line and provenance',async()=>{
 const source={rank:1,file_path:'src/main.py',start_line:2,end_line:5,similarity_score:.9,cited_in_answer:true,included_in_prompt:true}
 const open=vi.fn()
 setup(()=>new Response('event: done\ndata: '+JSON.stringify({answer:'Entry lives here.',grounded:true,abstained:false,sources:[source]})+'\n\n'),open)
 const el=await compose();fireEvent.submit(el.closest('form')!)
 fireEvent.click(await screen.findByRole('button',{name:/src\/main.py:2-5/}))
 fireEvent.click(screen.getByRole('button',{name:/Open src\/main.py/}))
 expect(open).toHaveBeenCalledWith('r',source)
})
