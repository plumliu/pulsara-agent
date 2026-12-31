import {describe,expect,it} from 'vitest';
import type {ToolTrace} from '../../frontend/lib/pulsara-types';
import type {ToolBusinessValue} from '../../frontend/lib/tool-business-value';
import {builtinToolSummary} from '../../frontend/lib/builtin-tool-summary';
import {toolResultCanExpand} from '../../frontend/lib/tool-result-display';
function trace(name:string,value?:ToolBusinessValue,args:unknown={},extra:Partial<ToolTrace>={}):ToolTrace {
 return {id:'call',kind:'tool',toolName:name,title:name,subtitle:'',status:'completed',resultState:'SUCCESS',
  argumentsJson:JSON.stringify(args),businessValue:value,...extra};
}
const value=(meta:Record<string,unknown>={},content:ToolBusinessValue['content']=[],fields:Record<string,unknown>={}):ToolBusinessValue=>({...fields,meta:{status:'SUCCESS',...meta},content});
describe('builtin summaries from saved typed business values',()=>{
 it.each([
  ['read_file',value({total_lines:42},[{type:'text',value:'RAW FILE'}],{target:{kind:'PATH',path:'src/main.py'}}),{},['42','src/main.py']],
  ['search_file_content',value({},[{type:'object',value:{line:8}},{type:'object',value:{line:9}}]),{pattern:'TODO'},['2','TODO']],
  ['find_files',value({},[{type:'target',value:{kind:'PATH',path:'a.py'}}]),{glob:'*.py'},['1','*.py']],
  ['search_file_content',value({},[{type:'object',value:{target:{kind:'PATH',path:'a.py'},count:3}}]),{output_mode:'count'},['1']],
  ['search_file_content',value({},[{type:'target',value:{kind:'PATH',path:'a.py'}}]),{output_mode:'files_only'},['1']],
  ['write_file',value({bytes_written:123}),{},['123']],
  ['query_processes',value({},[{type:'object',value:{target:{kind:'PROCESS',process_id:'private-id'}}}]),{},['1']],
  ['query_memory',value({},[{type:'object',value:{statement:'RAW MEMORY'}}]),{query:'project'},['1','project']],
  ['exec_cell',value({cell_status:'completed',pending_calls:0},[],{target:{kind:'CELL',cell_id:'cell:aaaaaaaaaaaaaaaaaaaaaaaaaa'}}),{target:{kind:'PATH',path:'script.js'}},['script.js']],
 ] as const)('%s shows public facts without dumping metadata',(name,business,args,facts)=>{
  const summary=builtinToolSummary(trace(name,business,args));
  for (const fact of facts) expect(summary?.subtitle).toContain(fact);
  const countsOnly = business.content.map(part => {
   if (part.type === 'text') return {...part, value: ''};
   if (part.type === 'image') return part;
   return {...part, value: {}};
  });
  expect(builtinToolSummary(trace(name,{...business, content:countsOnly},args))).toEqual(summary);
  expect(summary?.subtitle).not.toContain(business.meta.status);
 });
 it('does not expose private targets or the edit body',()=>{
  const image=builtinToolSummary(trace('view_image',value(),{target:{kind:'IMAGE_REF',image_ref:'private-id'}}));
  expect(image?.subtitle).not.toContain('private-id');
  expect(image?.subtitle).not.toBe(builtinToolSummary(trace('view_image',value()))?.subtitle);
  const next=builtinToolSummary(trace('read_file',value(),{target:{kind:'NEXT',ref:'private-id'}}));
  expect(next?.subtitle).not.toContain('private-id');
  expect(next?.title).not.toBe(builtinToolSummary(trace('read_file',value()))?.title);
  const edit=builtinToolSummary(trace('edit_file',value({},[{type:'text',value:'RAW DIFF'}]),{target:{kind:'PATH',path:'src/main.py'}}));
  expect(edit?.subtitle).toContain('src/main.py');
  expect(edit?.subtitle).not.toContain('RAW DIFF');
 });
 it.each([
  ['exec_process','',7],
  ['manage_process','close_stdin',7],
  ['manage_process','wait',7],
  ['manage_process','write',7],
  ['manage_process','kill',-15],
 ] as const)('uses saved %s/%s process status despite conflicting display and private facts',(name,action,code)=>{
  const summary=(status:string,exitCode:number|null)=>{
   const item=trace(name,value({process_status:status,exit_code:exitCode,cwd:'/internal'},[{type:'text',value:'RAW OUTPUT'}],{target:{kind:'PROCESS',process_id:'private-id'}}),{action});
   const saved=builtinToolSummary(item);
   item.resultText='{"status":"running","exit_code":-1}';
   item.resultFacts={status:'running',exit_code:-1};
   expect(builtinToolSummary(item)).toEqual(saved);
   const publicResult=value({process_status:status,exit_code:exitCode});
   expect(builtinToolSummary(trace(name,publicResult,{action}))).toEqual(saved);
   return saved?.subtitle;
  };
  const running=summary('RUNNING',null),success=summary('EXITED',0),failure=summary('EXITED',code);
  expect(failure).toContain(String(code));
  expect(new Set([running,success,failure]).size).toBe(3);
 });
 it('keeps cancellation, failure and missing confirmed results distinct',()=>{
  const missing=builtinToolSummary(trace('write_file',undefined,{}, {status:'cancelled',resultState:undefined}));
  const cancelled=builtinToolSummary(trace('write_file',value({status:'CANCELLED'}),{}, {status:'cancelled',resultState:'CANCELLED'}));
  const failed=builtinToolSummary(trace('write_file',value({status:'ERROR'}),{}, {status:'failed',resultState:'APPLICATION_ERROR'}));
  expect(new Set([missing!.subtitle,cancelled!.subtitle,failed!.subtitle]).size).toBe(3);
 });
 it('counts only accepted presentation targets',()=>{
  const resultFacts={presentation_targets:[{target:{kind:'PATH',path:'/one'}}]};
  const summary=builtinToolSummary(trace('open_in_pulsara',value(),{targets:[{},{}]},{resultFacts}));
  expect(summary?.subtitle).toContain(String(resultFacts.presentation_targets.length));
  expect(summary?.subtitle).not.toContain('/one');
 });
 it.each([
  ['read_mcp_resource',{target:{kind:'MCP_RESOURCE',uri:'docs://guide'}},{target:{kind:'MCP_CONNECTION',server_id:'docs'}}],
  ['query_memory',{query:'project'},{target:{kind:'MEMORY',memory_id:'memory:aaaaaaaaaaaaaaaaaaaaaaaaaa'}}],
  ['manage_memory',{action:'edit'},{action:'delete'}],
  ['exit_plan',{plan:'# Plan'},{}],
 ] as const)('distinguishes %s operations by their arguments',(name,first,second)=>{
  expect(builtinToolSummary(trace(name,value(),first))!.title).not.toBe(builtinToolSummary(trace(name,value(),second))!.title);
 });
 it('distinguishes waiting for work from waiting for an agent without disclosing their ids',()=>{
  const running={status:'running'} as const;
  const works=[{kind:'WORK',work_id:'work:aaaaaaaaaaaaaaaaaaaaaaaaaa'}];
  const agents=[{kind:'AGENT',agent_id:'agent:aaaaaaaaaaaaaaaaaaaaaaaaaa'}];
  const work=builtinToolSummary(trace('wait_agent',undefined,{works},running))!;
  const agent=builtinToolSummary(trace('wait_agent',undefined,{agents},running))!;
  expect(work.subtitle).not.toBe(agent.subtitle);
  expect(work.subtitle).not.toContain(works[0].work_id);
  expect(agent.subtitle).not.toContain(agents[0].agent_id);
 });
});

it('summarizes web query and page title from public results without service routing details',()=>{
 const search=trace('web_search',value({},[{type:'object',value:{target:{kind:'URL',url:'https://example.com'}}}]),{query:'current release'}, {resultFacts:{provider:'internal-provider',attempts:3}});
 expect(toolResultCanExpand(search,false)).toBe(true);
 const summary=builtinToolSummary(search);
 expect(summary?.subtitle).toContain('current release');
 expect(summary?.subtitle).toContain('1');
 expect(summary).toEqual(builtinToolSummary({...search,resultFacts:undefined}));
 const fetch=trace('web_fetch',value({title:'API reference'},[{type:'text',value:'RAW PAGE'}],{target:{kind:'URL',url:'https://example.com'}}),{target:{kind:'URL',url:'https://example.com'}});
 expect(toolResultCanExpand(fetch,false)).toBe(true);
 expect(toolResultCanExpand(trace('query_capabilities',value()),false)).toBe(false);
 expect(builtinToolSummary(fetch)?.subtitle).toContain('API reference');
 expect(builtinToolSummary(fetch)?.subtitle).not.toContain('RAW PAGE');
 expect(builtinToolSummary({...fetch,status:'running',businessValue:undefined})?.subtitle).toContain('https://example.com');
});
