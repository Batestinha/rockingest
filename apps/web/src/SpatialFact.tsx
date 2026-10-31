import {Collapse,Descriptions,Form,Input,Select,Space,Tag,Typography} from 'antd';
import type {SourceSpatialObservationV1} from '@topomare/rockingest-core';
import {t} from './i18n.js';
import {fieldLabel} from './factReviewPresentation.js';

export function isSpatial(value:unknown):value is SourceSpatialObservationV1 {
  return !!value&&typeof value==='object'&&'contract' in value&&value.contract==='source.spatial-observation.v1';
}

export function SpatialFact({value}:{value:SourceSpatialObservationV1}){
  const geometry=value.normalized?.geometry;
  const coordinates=geometry?.type==='Point'?`${geometry.coordinates[1]}, ${geometry.coordinates[0]}`:geometry?`${geometry.type} · ${t('Geographic geometry')}`:t('Unlocated');
  const items=[
    {key:'role',label:t('Location role'),children:t(fieldLabel(value.role))},
    {key:'raw',label:t('Source location'),children:value.raw.coordinateText??value.raw.relativeLocation??value.raw.geometryText??t('Not stated')},
    {key:'position',label:t('WGS84 latitude, longitude'),children:coordinates},
    {key:'accuracy',label:t('Positional accuracy'),children:value.positionalUncertainty?`${value.positionalUncertainty.horizontalMetres} m · ${value.positionalUncertainty.method}`:t('Unknown')},
    {key:'precision',label:t('Source precision'),children:value.raw.precisionText??t('Unknown')},
    {key:'extent',label:t('Extent'),children:value.raw.extentText??(value.extent?t('Source boundary'):t('Unknown'))},
  ];
  return <Space direction="vertical" className="full-width spatial-fact">
    {!geometry?<Tag>{t('Location unresolved')}</Tag>:null}
    <Descriptions size="small" layout="vertical" column={1} items={items}/>
    {value.unknownReasons.normalization?<Typography.Text type="secondary">{value.unknownReasons.normalization}</Typography.Text>:null}
    <div onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()}><Collapse size="small" ghost items={[{key:'reference',label:t('Reference system and limitations'),children:<>
      <Descriptions size="small" layout="vertical" column={1} items={[
        {key:'crs',label:t('Source CRS'),children:value.raw.crs??t('Unknown')},
        {key:'datum',label:t('Source datum'),children:value.raw.datum??t('Unknown')},
        {key:'axes',label:t('Source axis order'),children:value.raw.axisOrder?t(fieldLabel(value.raw.axisOrder)):t('Unknown')},
        {key:'relative',label:t('Relative location'),children:value.raw.relativeLocation??t('Not stated')},
      ]}/>
      <ul>{Object.values(value.unknownReasons).filter(Boolean).map((reason,index)=><li key={index}>{reason}</li>)}</ul>
      {geometry&&geometry.type!=='Point'?<pre className="spatial-geometry">{JSON.stringify(geometry,null,2)}</pre>:null}
      {value.normalization?<Typography.Text type="secondary">{value.normalization.software} {value.normalization.softwareVersion} · {value.normalization.operation}</Typography.Text>:null}
    </>}]}/></div>
  </Space>;
}

/** A correction requests new interpretation; derived geometry is never hand-edited. */
export function SpatialFactEditor({value,onChange}:{value:SourceSpatialObservationV1;onChange:(value:unknown)=>void}){
  const change=(key:string,next:unknown)=>onChange({...value,raw:{...value.raw,[key]:next}});
  const labels={coordinateText:'Coordinates as printed',crs:'Source CRS',datum:'Source datum',precisionText:'Source precision',
    uncertaintyText:'Source accuracy statement',extentText:'Source extent statement',relativeLocation:'Relative location',geometryText:'Source geographic geometry'};
  return <Form layout="vertical">
    <Form.Item label={t('Location role')}><Select value={value.role} aria-label={t('Location role')}
      options={['subject_position','area_reference','entrance','parking','trailhead','approach','boundary','unknown'].map(role=>({value:role,label:t(fieldLabel(role))}))}
      onChange={role=>onChange({...value,role})}/></Form.Item>
    <Form.Item label={t('Location evidence')}><Select value={value.raw.basis} aria-label={t('Location evidence')}
      options={['printed_coordinates','map_link','source_geometry','relative_description'].map(basis=>({value:basis,label:t(fieldLabel(basis))}))}
      onChange={basis=>change('basis',basis)}/></Form.Item>
    {(['coordinateText','crs','datum','precisionText','uncertaintyText','extentText','relativeLocation','geometryText'] as const).map(key=><Form.Item key={key} label={t(labels[key])}>
      <Input.TextArea aria-label={t(labels[key])} autoSize={{minRows:1,maxRows:5}} value={value.raw[key]??''}
        placeholder={t('Not stated')} onChange={event=>change(key,event.target.value||null)}/>
    </Form.Item>)}
    <Form.Item label={t('Source axis order')}><Select value={value.raw.axisOrder??'unknown'} aria-label={t('Source axis order')}
      options={['unknown','longitude_latitude','latitude_longitude','easting_northing','northing_easting'].map(axis=>({value:axis,label:t(fieldLabel(axis))}))}
      onChange={axis=>change('axisOrder',axis==='unknown'?null:axis)}/></Form.Item>
    <Typography.Paragraph type="secondary">{t('Rockingest will check the corrected source values and recompute the location before approval.')}</Typography.Paragraph>
  </Form>;
}
