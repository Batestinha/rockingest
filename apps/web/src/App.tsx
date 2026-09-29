import { AUTH_INVALID_EVENT, SIGNED_OUT_EVENT, authCopy, autoSignIn, resetLoginAttempt } from "./browser-auth.js";
import { Alert, App as AntApp, Button, Card, ConfigProvider, Layout, Space, Spin, Tabs, Typography } from "antd";
import { Home, LogIn, LogOut, Settings2, ListFilter } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, beginLogin, ingestApi, type Session, type WorkspaceAccess } from "./api.js";
import { SourceDetailScreen, SourceQueueScreen, SourceSettings } from "./SourceWorkspace.js";
import { TopoWorkspace } from "./TopoWorkspace.js";
import { ReconciliationWorkspace } from "./ReconciliationWorkspace.js";
import { SourceEditions } from "./SourceEditions.js";
import "./styles.css";

const {Header,Content}=Layout;
const {Text,Title}=Typography;
type Location={view:"queue"|"settings"|"source"|"document"|"reconciliation";sourceId?:string;documentId?:string;pageId?:string;cycleId?:string;tab?:"review"|"history";subjectId?:string;section?:"matches"|"editions"};
const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/iu;
function currentLocation():Location {
  const query=new URLSearchParams(window.location.search);
  const sourceId=query.get("source");
  const documentId=query.get("document");
  const pageId=query.get("page");
  const cycleId=query.get("cycle");
  const tab=query.get("tab");
  const subjectId=query.get("subject");
  if(query.get("view")==="reconciliation")return {view:"reconciliation",
    ...(sourceId&&uuid.test(sourceId)?{sourceId}:{}),...(documentId&&uuid.test(documentId)?{documentId}:{}),
    ...(pageId&&uuid.test(pageId)?{pageId}:{}),...(cycleId&&uuid.test(cycleId)?{cycleId}:{}),
    ...(tab==="review"||tab==="history"?{tab}:{}),...(subjectId&&uuid.test(subjectId)?{subjectId}:{}),
    section:query.get("section")==="editions"?"editions":"matches"};
  if(query.get("view")==="document"&&documentId&&uuid.test(documentId))return {
    view:"document",documentId,...(sourceId&&uuid.test(sourceId)?{sourceId}:{}),...(pageId&&uuid.test(pageId)?{pageId}:{})};
  if(query.get("view")==="source"&&sourceId&&uuid.test(sourceId))return {view:"source",sourceId,
    ...(documentId&&uuid.test(documentId)?{documentId}:{}),...(pageId&&uuid.test(pageId)?{pageId}:{}),
    ...(cycleId&&uuid.test(cycleId)?{cycleId}:{}),...(tab==="review"||tab==="history"?{tab}:{})};
  return {view:query.get("view")==="settings"?"settings":"queue"};
}
function Workspace({session,access}:{session:Session;access:WorkspaceAccess}){
  const {message}=AntApp.useApp();
  const [location,setLocation]=useState<Location>(currentLocation);
  const visibleView=(location.view==="settings"&&!access.configure)||(location.view==="reconciliation"&&!access.review)?"queue":location.view;
  useEffect(()=>{const pop=()=>setLocation(currentLocation());window.addEventListener("popstate",pop);return()=>window.removeEventListener("popstate",pop);},[]);
  const navigate=(next:Location)=>{
    const query=new URLSearchParams({view:next.view});if(next.sourceId)query.set("source",next.sourceId);
    if(next.documentId)query.set("document",next.documentId);
    if(next.pageId)query.set("page",next.pageId);
    if(next.cycleId)query.set("cycle",next.cycleId);
    if(next.tab)query.set("tab",next.tab);
    if(next.subjectId)query.set("subject",next.subjectId);
    if(next.section)query.set("section",next.section);
    window.history.pushState({},"",`?${query}`);setLocation(next);
  };
  const logout=async()=>{try{await ingestApi.logout();}catch(reason){void message.error(reason instanceof Error?reason.message:"Logout failed.");}};
  return <Layout className="app-shell">
    <Header className="app-header">
      <div className="brand-lockup"><Text className="eyebrow">TOPOMARE</Text><Title level={3}>Rockingest</Title></div>
      <nav className="workspace-nav" aria-label="Rockingest workspace">
        <Button type={visibleView!=="settings"&&visibleView!=="reconciliation"?"primary":"text"} icon={<ListFilter size={16}/>} onClick={()=>navigate({view:"queue"})}>Source queue</Button>
        {access.review?<Button type={visibleView==="reconciliation"?"primary":"text"} onClick={()=>navigate({view:"reconciliation"})}>Compare sources</Button>:null}
        {access.configure?<Button type={visibleView==="settings"?"primary":"text"} icon={<Settings2 size={16}/>} onClick={()=>navigate({view:"settings"})}>Settings</Button>:null}
      </nav>
      <Space wrap className="session-actions"><Text className="signed-in-user">{session.user.displayName}</Text>
        <Button icon={<Home size={16}/>} href="/api/v1/auth/hub">{authCopy().hub}</Button>
        <Button icon={<LogOut size={16}/>} onClick={()=>void logout()}>{authCopy().logout}</Button></Space>
    </Header>
    <Content className="workspace-content">
      {visibleView==="queue"?<SourceQueueScreen access={access} onOpen={sourceId=>navigate({view:"source",sourceId})}/>:null}
      {visibleView==="source"&&location.sourceId?<SourceDetailScreen key={location.sourceId} sourceId={location.sourceId} access={access}
        onBack={()=>navigate({view:"queue"})}
        selection={location} onSelectionChange={selection=>navigate({view:"source",sourceId:location.sourceId!,
          ...(selection.documentId?{documentId:selection.documentId}:{}),...(selection.pageId?{pageId:selection.pageId}:{}),
          ...(selection.cycleId?{cycleId:selection.cycleId}:{}),...(selection.tab?{tab:selection.tab}:{})})}
        onOpenDocument={(documentId,pageId)=>navigate({view:"document",...(location.sourceId?{sourceId:location.sourceId}:{}),documentId,...(pageId?{pageId}:{})})}
        onCompareSource={documentId=>navigate({...location,view:"reconciliation",documentId,section:"matches"})}/>:null}
      {visibleView==="reconciliation"?<>
        <Button type="link" onClick={()=>{const {subjectId,section,...sourceLocation}=location;
          navigate(location.sourceId?{...sourceLocation,view:"source"}:{view:"queue"});}}>{location.sourceId?"Source detail":"Source queue"}</Button>
        <Tabs activeKey={location.section??"matches"} onChange={section=>navigate({...location,section:section==="editions"?"editions":"matches"})}
          items={[{key:"matches",label:"Matches and field conflicts",children:
            <ReconciliationWorkspace key={location.documentId??"all"} canOperate={access.operate} canSubmit={access.submit}
              {...(location.documentId?{sourceDocumentId:location.documentId}:{})} {...(location.subjectId?{initialSubjectId:location.subjectId}:{})}
              onSubjectChange={subjectId=>{const {subjectId:previous,...next}=location;navigate({...next,...(subjectId?{subjectId}:{})});}}/>},
            {key:"editions",label:"Works and editions",children:<SourceEditions key={location.documentId??"all"} canConfigure={access.configure}
              {...(location.documentId?{sourceDocumentId:location.documentId}:{})}/>}]}/>
      </>:null}
      {visibleView==="document"&&location.documentId?<>
        <Button type="link" onClick={()=>navigate(location.sourceId?{view:"source",sourceId:location.sourceId,
          ...(location.pageId?{pageId:location.pageId}:{}),...(location.documentId?{documentId:location.documentId}:{})}:{view:"queue"})}>
          {location.sourceId?"Source detail":"Source queue"}
        </Button>
        <TopoWorkspace key={location.documentId} id={location.documentId} access={access} initialPageId={location.pageId}
          onPageChange={pageId=>navigate({...location,pageId})}/>
      </>:null}
      {visibleView==="settings"?<SourceSettings access={access}/>:null}
    </Content>
  </Layout>;
}
function SessionBoundary(){
  const generation=useRef(0);const stopped=useRef(false);
  const [session,setSession]=useState<Session>();
  const [access,setAccess]=useState<WorkspaceAccess>({view:false,review:false,operate:false,submit:false,configure:false});
  const [loading,setLoading]=useState(true);const [error,setError]=useState<string>();
  const load=useCallback(()=>{
    if(stopped.current)return;
    const attempt=++generation.current;
    void ingestApi.session().then(async value=>{
      const [view,review,operate,submit,configure]=await Promise.allSettled([
        ingestApi.viewAuthorization(),ingestApi.reviewAuthorization(),ingestApi.operationAuthorization(),
        ingestApi.submissionAuthorization(),ingestApi.configurationAuthorization()]);
      for(const result of [view,review,operate,submit,configure]){
        if(result.status==="fulfilled"&&result.value.topomareUserId!==value.user.id)
          throw new ApiError(502,"identity_projection_mismatch","Platform returned inconsistent session identities.");
        if(result.status==="rejected"&&(!(result.reason instanceof ApiError)||result.reason.status!==403))throw result.reason;
      }
      if(view.status!=="fulfilled")throw new ApiError(403,"application_access_denied","This account has no Rockingest view grant.");
      const next={view:true,review:review.status==="fulfilled",operate:operate.status==="fulfilled",
        submit:submit.status==="fulfilled",configure:configure.status==="fulfilled"};
      if(attempt!==generation.current)return;
      resetLoginAttempt();setAccess(next);setSession(value);setError(undefined);
    }).catch((reason:unknown)=>{
      if(attempt!==generation.current)return;
      setSession(undefined);
      if(reason instanceof ApiError&&reason.status===401){
        if(reason.code==="session_signed_out"){stopped.current=true;setError(authCopy().signedOut);}
        else if(!autoSignIn("/api"))setError(authCopy().loop);
      }else setError(reason instanceof Error?reason.message:authCopy().failed);
    }).finally(()=>{if(attempt===generation.current)setLoading(false);});
  },[]);
  useEffect(()=>{
    const visible=()=>{if(document.visibilityState==="visible")load();};
    const signedOut=()=>{stopped.current=true;++generation.current;setSession(undefined);setLoading(false);setError(authCopy().signedOut);};
    load();window.addEventListener("focus",load);window.addEventListener("pageshow",load);
    document.addEventListener("visibilitychange",visible);window.addEventListener(AUTH_INVALID_EVENT,load);window.addEventListener(SIGNED_OUT_EVENT,signedOut);
    return()=>{++generation.current;window.removeEventListener("focus",load);window.removeEventListener("pageshow",load);
      document.removeEventListener("visibilitychange",visible);window.removeEventListener(AUTH_INVALID_EVENT,load);window.removeEventListener(SIGNED_OUT_EVENT,signedOut);};
  },[load]);
  if(loading)return <Layout className="app-shell shell-loading"><Header className="app-header"><Title level={3}>Rockingest</Title><Spin/></Header>
    <Content className="workspace-content"><Card><Spin size="large" tip="Checking Platform access"/></Card></Content></Layout>;
  if(!session)return <div className="session-screen"><Card className="session-card"><Text className="eyebrow">TOPOMARE</Text><Title level={2}>Rockingest</Title>
    {error?<Alert type="error" showIcon message={error}/>:<Spin/>}
    {error===authCopy().signedOut||error===authCopy().loop?<Button type="primary" size="large" icon={<LogIn size={18}/>} onClick={beginLogin}>{authCopy().login}</Button>:null}
  </Card></div>;
  return <Workspace session={session} access={access}/>;
}
export function App(){return <ConfigProvider theme={{token:{colorPrimary:"#156f63",borderRadius:10,colorBgLayout:"#f4f1e9",fontFamily:"Inter, ui-sans-serif, system-ui, sans-serif"}}}>
  <AntApp><SessionBoundary/></AntApp></ConfigProvider>;}
