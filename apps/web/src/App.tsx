import { WorkspacePreferences } from "./WorkspacePreferences.js";
import { t } from "./i18n.js";
import { BackgroundWork } from "./BackgroundWork.js";
import { getPreferences } from "./workspace-preferences.js";
import { useWorkspacePreferences } from "./use-workspace-preferences.js";
import { theme as antTheme } from "antd";
import enUS from "antd/locale/en_US.js";
import ptPT from "antd/locale/pt_PT.js";
import { AUTH_INVALID_EVENT, SIGNED_OUT_EVENT, authCopy, autoSignIn, resetLoginAttempt } from "./browser-auth.js";
import { Alert, App as AntApp, Button, Card, ConfigProvider, Drawer, Layout, Space, Spin, Typography } from "antd";
import { Home, LogIn, LogOut, Settings2, ListFilter, Menu } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, beginLogin, ingestApi, archiveWorkspace, type Session, type WorkspaceAccess } from "./api.js";
import {SourcesHome,FactReviewScreen} from "./UnattendedWorkspace.js";
import {ProcessingSettingsScreen} from "./ProcessingSettings.js";
import {SignInBanner} from "./SignInBanner.js";
import {useApplicationUpdate} from "./applicationUpdate.js";
import './unattended.css';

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
  const updateAvailable=useApplicationUpdate();
  if(archiveWorkspace)access={...access,review:false,operate:false,submit:false,configure:false};
  useWorkspacePreferences();
  const {message}=AntApp.useApp();
  const [location,setLocation]=useState<Location>(currentLocation);
  const [menuOpen,setMenuOpen]=useState(false);
  const visibleView=location.view==="reconciliation"||location.view==="settings"&&!access.configure?"queue":location.view;
  useEffect(()=>{const pop=()=>setLocation(currentLocation());window.addEventListener("popstate",pop);return()=>window.removeEventListener("popstate",pop);},[]);
  const navigate=(next:Location)=>{
    setMenuOpen(false);
    const query=new URLSearchParams({view:next.view});if(next.sourceId)query.set("source",next.sourceId);
    if(archiveWorkspace)query.set('workspace','archive');
    if(next.documentId)query.set("document",next.documentId);
    if(next.pageId)query.set("page",next.pageId);
    if(next.cycleId)query.set("cycle",next.cycleId);
    if(next.tab)query.set("tab",next.tab);
    if(next.subjectId)query.set("subject",next.subjectId);
    if(next.section)query.set("section",next.section);
    window.history.pushState({},"",`?${query}`);setLocation(next);
  };
  const logout=async()=>{try{await ingestApi.logout();}catch(reason){void message.error(reason instanceof Error?reason.message:"Logout failed.");}};
  const navigation=<nav className="workspace-nav" aria-label={t("RockIngest workspace")}>
        <Button href={archiveWorkspace?'?view=queue':'?workspace=archive&view=queue'}>{t(archiveWorkspace?'Active workspace':'Archive')}</Button>
        <Button type={visibleView!=="settings"?"primary":"text"} icon={<ListFilter size={16}/>} onClick={()=>navigate({view:"queue"})}>{t("Sources")}</Button>
        {access.configure?<Button type={visibleView==="settings"?"primary":"text"} icon={<Settings2 size={16}/>} onClick={()=>navigate({view:"settings"})}>{t("Settings")}</Button>:null}
      </nav>;
  const sessionActions=<Space wrap className="session-actions">{archiveWorkspace?null:<BackgroundWork endpoint="/api/workspace/v1/background-work"/>}<WorkspacePreferences /><Text className="signed-in-user">{session.user.displayName}</Text>
        <Button icon={<Home size={16}/>} href="/api/v1/auth/hub">{authCopy().hub}</Button>
        <Button icon={<LogOut size={16}/>} onClick={()=>void logout()}>{authCopy().logout}</Button></Space>;
  const reviewing=(visibleView==='source'||visibleView==='document')&&Boolean(location.sourceId||location.documentId);
  return <Layout className={`app-shell${reviewing?' review-shell':''}`}>
    <Header className="app-header">
      <div className="brand-lockup"><Text className="eyebrow">TOPOMARE</Text><Text className="brand-name">RockIngest</Text></div>
      {navigation}{sessionActions}
      <Button className="mobile-menu-button" aria-label={t('Open menu')} icon={<Menu size={22}/>} onClick={()=>setMenuOpen(true)}/>
      <Drawer rootClassName="mobile-workspace-menu" title="RockIngest" open={menuOpen} onClose={()=>setMenuOpen(false)} width="min(360px,100vw)">
        {navigation}{sessionActions}
      </Drawer>
    </Header>
    <Content className="workspace-content">
      {updateAvailable?<Alert className="application-update" type="warning" showIcon message={t("Update RockIngest")} description={t("An update is ready for this page. Finish any edits you have open, then update. Unfinished uploads can be resumed afterwards.")}
        action={<Button type="primary" onClick={()=>window.location.reload()}>{t("Update RockIngest")}</Button>}/>:null}
      {access.configure&&!archiveWorkspace&&visibleView!=="settings"?<SignInBanner onOpen={()=>navigate({view:"settings"})}/>:null}
      {archiveWorkspace?<Alert type="info" showIcon message={t("Read-only archive")} description={t("These sources and results belong to the previous engine. Processing and review changes are disabled.")}/>:null}
      {visibleView==="queue"?<SourcesHome access={access} onOpen={sourceId=>navigate({view:"source",sourceId})}/>:null}
      {(visibleView==="source"||visibleView==="document")&&(location.sourceId||location.documentId)?<FactReviewScreen key={location.sourceId??location.documentId}
        sourceId={location.sourceId??location.documentId!} initialDocumentId={location.sourceId?location.documentId:undefined} access={access} onBack={()=>navigate({view:"queue"})}/>:null}
      {visibleView==="settings"?<ProcessingSettingsScreen access={access}/>:null}
    </Content>
  </Layout>;
}
function SessionBoundary(){
  useWorkspacePreferences();
  const generation=useRef(0);const stopped=useRef(false);
  const [session,setSession]=useState<Session>();
  const [access,setAccess]=useState<WorkspaceAccess>({view:false,review:false,operate:false,submit:false,configure:false});
  const [loading,setLoading]=useState(true);const [error,setError]=useState<string>();
  const load=useCallback(()=>{
    if(stopped.current)return;
    const attempt=++generation.current;
    void ingestApi.session().then(async value=>{
      const [view,review,operate,configure]=await Promise.allSettled([
        ingestApi.viewAuthorization(),ingestApi.reviewAuthorization(),ingestApi.operationAuthorization(),
        ingestApi.configurationAuthorization()]);
      for(const result of [view,review,operate,configure]){
        if(result.status==="fulfilled"&&result.value.topomareUserId!==value.user.id)
          throw new ApiError(502,"identity_projection_mismatch","Platform returned inconsistent session identities.");
        if(result.status==="rejected"&&(!(result.reason instanceof ApiError)||result.reason.status!==403))throw result.reason;
      }
      if(view.status!=="fulfilled")throw new ApiError(403,"application_access_denied","This account has no RockIngest view grant.");
      const next={view:true,review:review.status==="fulfilled",operate:operate.status==="fulfilled",
        submit:review.status==="fulfilled",configure:configure.status==="fulfilled"};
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
  if(loading)return <Layout className="app-shell shell-loading"><Header className="app-header"><Text className="brand-name">RockIngest</Text><Spin/></Header>
    <Content className="workspace-content"><Card><Spin size="large" tip={t("Checking Platform access")}/></Card></Content></Layout>;
  if(!session)return <div className="session-screen"><Card className="session-card"><Text className="eyebrow">TOPOMARE</Text><Title level={2}>RockIngest</Title>
    {error?<Alert type="error" showIcon message={error}/>:<Spin/>}
    {error===authCopy().signedOut||error===authCopy().loop?<Button type="primary" size="large" icon={<LogIn size={18}/>} onClick={beginLogin}>{authCopy().login}</Button>:null}
  </Card></div>;
  return <Workspace session={session} access={access}/>;
}
export function App(){
  const {theme,language}=useWorkspacePreferences();return <ConfigProvider locale={language === "pt" ? ptPT.default : enUS.default} theme={{algorithm:theme === "dark" ? antTheme.darkAlgorithm : antTheme.defaultAlgorithm,token:{colorPrimary:theme === "dark" ? "#58c59d" : "#156f63",colorTextSecondary:theme === "dark" ? "#b4c5bc" : "#52636c",colorTextTertiary:theme === "dark" ? "#b4c5bc" : "#52636c",colorTextDescription:theme === "dark" ? "#b4c5bc" : "#52636c",colorTextPlaceholder:theme === "dark" ? "#a9b7af" : "#626b73",colorTextLightSolid:theme === "dark" ? "#10251b" : "#ffffff",colorLink:theme === "dark" ? "#70cdb1" : "#12685d",colorWarning:theme === "dark" ? "#f5cc77" : "#735100",colorError:theme === "dark" ? "#ff9b98" : "#a61b26",borderRadius:10,colorBgLayout:theme === "dark" ? "#101b17" : "#f7f8fa",fontFamily:"Inter, ui-sans-serif, system-ui, sans-serif"}}}>
  <AntApp><SessionBoundary/></AntApp></ConfigProvider>;}
