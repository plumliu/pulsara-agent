import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {afterEach,expect,it,vi} from 'vitest';
import {ToolBusinessContent} from '../../frontend/components/tool-business-content';
import {FileLinkContext,FileMediaContext} from '../../frontend/components/file-link-context';
import type {ToolBusinessValue} from '../../frontend/lib/tool-business-value';

afterEach(cleanup);
it('renders file-search lines and counts with actionable paths and exact text',()=>{
 const open=vi.fn();
 const snippet='  foo\tfoo\n';
 const value:ToolBusinessValue={target:{kind:'PATH',path:'src'},meta:{status:'SUCCESS'},content:[
  {type:'object',value:{target:{kind:'PATH',path:'src/a.py'},line:7,text:snippet}},
  {type:'object',value:{target:{kind:'PATH',path:'src/b.py'},count:3}},
 ]};
 const {container}=render(<FileLinkContext.Provider value={{open}}><ToolBusinessContent value={value} toolName="search_file_content"/></FileLinkContext.Provider>);
 expect(container.querySelector('.tool-search-result pre')?.textContent).toBe(snippet);
 const rows = container.querySelectorAll('.tool-search-result');
 expect([...rows].map(row => [row.querySelector('a')?.textContent, Number(row.querySelector('header span')?.textContent?.match(/[0-9]+/)?.[0])])).toEqual([['src/a.py',7],['src/b.py',3]]);
 const link=screen.getByRole('link',{name:'src/a.py'});
 fireEvent.click(link);
 expect(open).toHaveBeenCalledExactlyOnceWith('src/a.py',link);
 expect(document.querySelector('details')).toBeNull();
});
it('shows original transcript text and actionable times, without dumping business metadata',()=>{
 const open=vi.fn();
 const value:ToolBusinessValue={target:{kind:'PATH',path:'audio.wav'},meta:{status:'SUCCESS',source:'subtitle',language:'zh'},internal_extra:'not useful to readers',content:[{type:'text',value:'请求范围说明\n'},{type:'object',value:{from:1,to:2,text:'原文\n不改写',visible_range:{from:1.5,to:2}}}]};
 render(<FileMediaContext.Provider value={{api:{} as never,ownerKey:'read',sessionId:'session',open}}><ToolBusinessContent value={value} toolName="read_transcript"/></FileMediaContext.Provider>);
 expect(document.querySelector('.tool-result-raw > header > span:not(.tool-result-path)')).toBeTruthy();
 expect(screen.getByText('原文 不改写')).toBeTruthy();
 fireEvent.click(screen.getByRole('button',{name:'0:01.000–0:02.000'}));
 expect(open).toHaveBeenCalledExactlyOnceWith('audio.wav',1);
 expect(screen.queryByText(/internal_extra|visible_range|SUCCESS|"meta"/)).toBeNull();
});
it('keeps general structured details closed until explicitly requested',()=>{
 render(<ToolBusinessContent value={{meta:{status:'SUCCESS'},content:[{type:'object',value:{answer:42}}]}}/>);
 const summary=document.querySelector('details summary')!;
 expect(summary.closest('details')?.open).toBe(false);
 expect(JSON.parse(summary.closest('details')!.querySelector('pre')!.textContent!)).toEqual({answer:42});
 expect(screen.queryByText(/"status"/)).toBeNull();
});
it('retains non-path targets as inspectable structured content',()=>{
 const target={kind:'SKILL',name:'example-skill'};
 render(<ToolBusinessContent value={{meta:{status:'SUCCESS'},content:[{type:'target',value:target}]}}/>);
 const details=document.querySelector('details')!;
 expect(details.open).toBe(false);
 expect(details.querySelector('pre')?.textContent).toBe(JSON.stringify(target,null,2));
});
it('explains an empty MCP result only when there is no other displayed content',()=>{
 const value:ToolBusinessValue={meta:{status:'SUCCESS'},content:[]};
 const {rerender}=render(<ToolBusinessContent toolName="call_mcp_tool" value={value}/>);
 expect(document.querySelector('.empty-result')).toBeTruthy();
 rerender(<ToolBusinessContent toolName="call_mcp_tool" value={{...value,structuredContent:null}}/>);
 expect(document.querySelector('.empty-result')).toBeNull();
 rerender(<ToolBusinessContent toolName="call_mcp_tool" value={{...value,target:{kind:'PATH',path:'src/a.py'}}}/>);
 expect(document.querySelector('.empty-result')).toBeNull();
 rerender(<ToolBusinessContent toolName="call_mcp_tool" value={value} inspectFields/>);
 expect(document.querySelector('.empty-result')).toBeNull();
});
it('shows top-level result fields only when requested, without duplicating content',()=>{
 const value:ToolBusinessValue={target:{kind:'PLUGIN',name:'demo'},meta:{status:'SUCCESS'},extra:'execution fact',content:[{type:'text',value:'business content'}],structuredContent:{answer:42}};
 const {rerender}=render(<ToolBusinessContent value={value}/>);
 expect(document.querySelectorAll('details')).toHaveLength(1);
 rerender(<ToolBusinessContent value={value} inspectFields/>);
 const inspected = document.querySelectorAll('details');
 expect(inspected).toHaveLength(2);
 const details = [...inspected].find(item => JSON.parse(item.querySelector('pre')!.textContent!).meta)!;
 expect(details.open).toBe(false);
 expect(JSON.parse(details.querySelector('pre')!.textContent!)).toEqual({target:value.target,meta:value.meta,extra:'execution fact'});
 expect(screen.getByText('business content')).toBeTruthy();
 expect([...inspected].filter(item => item!==details).map(item=>JSON.parse(item.querySelector('pre')!.textContent!))).toEqual([value.structuredContent]);
});

it.each([null,false,0,'',[],{forecast:'sunny',nested:{status:'business-data'}}])('keeps actual MCP structured value inspectable and copyable: %j', structuredContent=>{
 const copy=vi.fn();
 const encoded=JSON.stringify(structuredContent,null,2);
 const {container}=render(<ToolBusinessContent toolName="call_mcp_tool" onCopy={copy} value={{meta:{status:'SUCCESS'},content:[],structuredContent}}/>);
 const details=document.querySelector('details')!;
 expect(details.open).toBe(false);
 details.open=true;
 expect(details.querySelector('pre')?.textContent).toBe(encoded);
 fireEvent.click(screen.getByRole('button',{name:'复制结构化结果'}));
 expect(copy).toHaveBeenCalledExactlyOnceWith(encoded);
 expect(container.textContent).not.toContain('SUCCESS');
});

it('retains formal MCP content beside structuredContent and omits absent structured details',()=>{
 const {rerender}=render(<ToolBusinessContent toolName="call_mcp_tool" value={{meta:{status:'ERROR'},content:[{type:'text',value:'actual tool diagnostic'}],structuredContent:{completed:2}}}/>);
 expect(screen.getByText('actual tool diagnostic')).toBeTruthy();
 expect(JSON.parse(document.querySelector('details pre')!.textContent!)).toEqual({completed:2});
 rerender(<ToolBusinessContent toolName="call_mcp_tool" value={{meta:{status:'SUCCESS'},content:[{type:'text',value:'formal text only'}]}}/>);
 expect(screen.getByText('formal text only')).toBeTruthy();
 expect(document.querySelector('details')).toBeNull();
});

it('renders web search sources as actionable links with original snippets and dates',()=>{
 const value:ToolBusinessValue={meta:{status:'SUCCESS'},content:[{type:'object',value:{target:{kind:'URL',url:'https://example.com/docs'},title:'API reference',snippet:'Exact snippet\nwith line break',date:'2026-11-17'}}]};
 const {container}=render(<ToolBusinessContent toolName="web_search" value={value}/>);
 const link=screen.getByRole('link',{name:'API reference'});
 expect(link.getAttribute('href')).toBe('https://example.com/docs');
 expect(screen.getByText('2026-11-17')).toBeTruthy();
 expect(container.querySelector('pre')?.textContent).toBe('Exact snippet\nwith line break');
 expect(document.querySelector('details')).toBeNull();
 expect(container.textContent).not.toContain('SUCCESS');
});

it('keeps fetched markdown literal without loading its remote media or rendering page HTML',()=>{
 const body='# Actual page\n![remote](https://example.com/image.png)\n<script>bad()</script>\n[link](https://example.com/next)';
 const value:ToolBusinessValue={target:{kind:'URL',url:'https://example.com/page'},meta:{status:'SUCCESS',title:'Page title'},content:[{type:'text',value:body}]};
 const {container}=render(<ToolBusinessContent toolName="web_fetch" value={value}/>);
 expect(screen.getByText('Page title')).toBeTruthy();
 expect(screen.getByRole('link',{name:'https://example.com/page'}).getAttribute('href')).toBe('https://example.com/page');
 expect(container.querySelector('pre')?.textContent).toBe(body);
 expect(container.querySelector('img, script')).toBeNull();
 expect(container.querySelector('details')).toBeNull();
});

it('shows explicit empty web outcomes and retains failure text separately',()=>{
 const {rerender}=render(<ToolBusinessContent toolName="web_search" value={{meta:{status:'SUCCESS'},content:[]}}/>);
 const emptySearch = document.querySelector('.empty-result')!;
 expect(emptySearch).toBeTruthy();
 const message = emptySearch.textContent;
 rerender(<ToolBusinessContent toolName="web_fetch" value={{meta:{status:'SUCCESS'},content:[]}}/>);
 expect(document.querySelector('.empty-result')!.textContent).not.toBe(message);
 rerender(<ToolBusinessContent toolName="web_search" value={{meta:{status:'ERROR'},content:[{type:'text',value:'服务额度不足，免费服务也暂时不可用'}]}}/>);
 expect(document.querySelector('.empty-result')).toBeNull();
 expect(screen.getByText('服务额度不足，免费服务也暂时不可用')).toBeTruthy();
});

it('does not make unsafe web addresses actionable',()=>{
 const {container}=render(<ToolBusinessContent toolName="web_search" value={{meta:{status:'SUCCESS'},content:[{type:'object',value:{target:{kind:'URL',url:'javascript:alert(1)'},title:'unsafe'}}]}}/>);
 expect(screen.queryByRole('link')).toBeNull();
 expect(container.querySelector('details')?.open).toBe(false);
});
