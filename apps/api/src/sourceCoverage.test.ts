import assert from "node:assert/strict";
import test from "node:test";
import { webRouteTableCoverageIssues } from "./sourceCoverage.js";

const page={id:"page-1",artifact:{source:{kind:"web_snapshot"},tables:[{tableKey:"routes",headers:["#","Route Name","Grade"],
  rows:[{rowIndex:0,cells:[{columnIndex:0,text:"#",header:true},{columnIndex:1,text:"Route Name",header:true},{columnIndex:2,text:"Grade",header:true}]},
    {rowIndex:1,text:"1 | Cavalo Mata | 7C+",cells:[{columnIndex:0,text:"1"},{columnIndex:1,text:"Cavalo Mata"},{columnIndex:2,text:"7C+"}]},
    {rowIndex:2,text:"2 | Cavaleiro Negro | 8A+",cells:[{columnIndex:0,text:"2"},{columnIndex:1,text:"Cavaleiro Negro"},{columnIndex:2,text:"8A+"}]}]}]}};

function candidate(id:string,rowIndex:number,name:string){return {id,source_page_id:"page-1",entity_type:"sport_route",
  raw_payload:{name:{value:name},grade:{value:rowIndex===1?"7c+":"8a+"},tableContext:{sourceColumns:[
    {columnIndex:0,header:"#",rawValue:String(rowIndex)},
    {columnIndex:1,header:"Route Name",rawValue:rowIndex===1?"Cavalo Mata":"Cavaleiro Negro"},
    {columnIndex:2,header:"Grade",rawValue:rowIndex===1?"7C+":"8A+"}]}},
  normalized_payload:{tableKey:"routes",renderedTableRowIndex:rowIndex},source_citations:[]};}

test("a route table with one candidate cannot stand in for every source row",()=>{
  assert.deepEqual(webRouteTableCoverageIssues([page],[candidate("one",1,"Cavalo Mata")]),[
    {pageId:"page-1",tableKey:"routes",rowIndex:2,sourceText:"2 | Cavaleiro Negro | 8A+",
      sourceName:"Cavaleiro Negro",candidateIds:[],code:"missing_route_row"}
  ]);
});

test("row coverage rejects duplicate and misnamed candidates",()=>{
  const issues=webRouteTableCoverageIssues([page],[candidate("one",1,"Cavalo Mata"),candidate("two",1,"Cavalo Mata"),
    candidate("three",2,"Wrong name")]);
  assert.deepEqual(issues.map(issue=>issue.code),["duplicate_route_row","wrong_route_name"]);
});

test("a candidate must retain the source grade and route style",()=>{
  const styled={id:"page-1",artifact:{source:{kind:"web_snapshot"},tables:[{tableKey:"styled",
    headers:["Route Name","Grade","Style","Type","Sub Sector"],rows:[{rowIndex:0,
      text:"Stone | 6b | Boulder | Boulder | Boulder Abano",cells:[
        {columnIndex:0,text:"Stone"},{columnIndex:1,text:"6b"},{columnIndex:2,text:"Boulder"},
        {columnIndex:3,text:"Boulder"},{columnIndex:4,text:"Boulder Abano"}]}]}]}};
  const route={...candidate("stone",0,"Stone"),entity_type:"sport_route",raw_payload:{name:{value:"Stone"},
    grade:{value:"6a"},tableContext:{style:"Sport",type:"Boulder",subsector:"Boulder Abano",sourceColumns:[
      {columnIndex:0,header:"Route Name",rawValue:"Stone"},{columnIndex:1,header:"Grade",rawValue:"6b"},
      {columnIndex:2,header:"Style",rawValue:"Boulder"},{columnIndex:3,header:"Type",rawValue:"Boulder"},
      {columnIndex:4,header:"Sub Sector",rawValue:"Boulder Abano"}]}},
    normalized_payload:{tableKey:"styled",renderedTableRowIndex:0}};
  assert.deepEqual(webRouteTableCoverageIssues([styled],[route]).map(issue=>issue.code),
    ["wrong_route_grade","missing_route_context","wrong_route_kind"]);
});

test("a matching route still fails coverage when source table columns are dropped",()=>{
  const route=candidate("one",1,"Cavalo Mata");
  delete (route.raw_payload.tableContext as {sourceColumns?:unknown}).sourceColumns;
  const issues=webRouteTableCoverageIssues([page],[route]);
  assert.deepEqual(issues.filter(issue=>issue.rowIndex===1).map(issue=>issue.code),["missing_route_columns"]);
});

test("roped multipitch rows cannot be represented as single pitch sport routes",()=>{
  const multipitch={id:"page-1",artifact:{source:{kind:"web_snapshot"},tables:[{tableKey:"ropes",
    headers:["Route Name","Grade","Type"],rows:[{rowIndex:0,text:"South Face | V+ | Multipitch",
      cells:[{columnIndex:0,text:"South Face"},{columnIndex:1,text:"V+"},
        {columnIndex:2,text:"Multipitch"}]}]}]}};
  const route={id:"south",source_page_id:"page-1",entity_type:"sport_route",display_name:"South Face",
    raw_payload:{name:{value:"South Face"},grade:{value:"V+"},tableContext:{type:"Multipitch",
      sourceColumns:[{columnIndex:0,header:"Route Name",rawValue:"South Face"},
        {columnIndex:1,header:"Grade",rawValue:"V+"},
        {columnIndex:2,header:"Type",rawValue:"Multipitch"}]}},
    normalized_payload:{tableKey:"ropes",renderedTableRowIndex:0},source_citations:[]};
  assert.deepEqual(webRouteTableCoverageIssues([multipitch],[route]).map(issue=>issue.code),["wrong_route_kind"]);
});

test("a printed single pitch route cannot be reviewed as a boulder",()=>{
  const roped={id:"page-1",artifact:{source:{kind:"web_snapshot",sourceUrl:"https://www.cabodaroca.pt/sport"},
    tables:[{tableKey:"single",headers:["Route Name","Grade","Single/Multipitch"],
      rows:[{rowIndex:0,text:"Maria Mariposa | 6c+ | Single",cells:[
        {columnIndex:0,text:"Maria Mariposa"},{columnIndex:1,text:"6c+"},{columnIndex:2,text:"Single"}]}]}]}};
  const route={id:"maria",source_page_id:"page-1",entity_type:"boulder_problem",display_name:"Maria Mariposa",
    raw_payload:{name:{value:"Maria Mariposa"},grade:{value:"6c+"},tableContext:{sourceColumns:[
      {columnIndex:0,header:"Route Name",rawValue:"Maria Mariposa"},
      {columnIndex:1,header:"Grade",rawValue:"6c+"},
      {columnIndex:2,header:"Single/Multipitch",rawValue:"Single"}]}},
    normalized_payload:{tableKey:"single",renderedTableRowIndex:0},source_citations:[]};
  assert.deepEqual(webRouteTableCoverageIssues([roped],[route]).map(issue=>issue.code),["wrong_route_kind"]);
});
