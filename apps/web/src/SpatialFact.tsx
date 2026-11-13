import {Collapse,Descriptions,Form,Input,Select,Space,Tag,Typography} from 'antd';
import type {SourceSpatialObservationV1} from '@topomare/rockingest-core';
import {t} from './i18n.js';
import {fieldLabel} from './factReviewPresentation.js';

export function isSpatial(value:unknown):value is SourceSpatialObservationV1 {
  return !!value&&typeof value==='object'&&'contract' in value&&value.contract==='source.spatial-observation.v1';
}

// Why a location could not be placed, in reviewer terms. Unknown codes fall back to plain words.
const unlocatedReasons:Record<string,string>={
  relative_location_without_geographic_coordinates:'The source describes this place only relative to other places; it gives no coordinates.',
  missing_location_source:'The source gives no location for this subject.',
  redirect_without_location:'The source links elsewhere without stating a location.',
  unsupported_source_coordinate_system:'The source uses a coordinate system RockIngest cannot convert.',
  unknown_or_unsupported_source_crs:'The source does not say which coordinate system it uses.',
  unknown_source_geometry_axis_order:'The source does not make clear which number is latitude and which is longitude.',
  unknown_projected_axis_order_or_format:'The source does not make clear how its coordinates are written.',
  source_crs_and_datum_conflict:'The source states conflicting coordinate systems.',
  source_coordinates_out_of_range:'The printed coordinates are outside the valid range.',
  normalized_coordinates_out_of_range:'The converted coordinates are outside the valid range.',
  unpaired_geographic_coordinate:'The source gives only one of latitude and longitude.',
  invalid_source_geometry:'The printed shape is not a valid geographic shape.',
  source_geometry_too_large:'The printed shape is too large to use.',
  source_normalization_unavailable:'The location could not be converted to map coordinates.',
  captured_link_locator_unresolved:'The map link in the source could not be read.',
  captured_link_locator_invalid:'The map link in the source is not valid.',
  captured_link_locator_text_mismatch:'The map link does not match the text next to it.',
};
export const unlocatedReason=(reason:string)=>/^[a-z0-9_]+$/u.test(reason)?t(unlocatedReasons[reason]??fieldLabel(reason)):reason;

export function SpatialFact({value}:{value:SourceSpatialObservationV1}){
  const geometry=value.normalized?.geometry;
  const stated=value.raw.coordinateText??value.raw.relativeLocation??value.raw.geometryText;
  // Show what the source says and what is known; unknown details stay under the reference section.
  const items=[
    ...(value.role&&value.role!=='subject_position'&&value.role!=='unknown'?[{key:'role',label:t('Location role'),children:t(fieldLabel(value.role))}]:[]),
    {key:'raw',label:t('Source location'),children:stated??t('Not stated')},
    ...(geometry?[{key:'position',label:t('WGS84 latitude, longitude'),children:geometry.type==='Point'?`${geometry.coordinates[1]}, ${geometry.coordinates[0]}`:`${geometry.type} · ${t('Geographic geometry')}`}]:[]),
    ...(value.positionalUncertainty?[{key:'accuracy',label:t('Positional accuracy'),children:`${value.positionalUncertainty.horizontalMetres} m · ${value.positionalUncertainty.method}`}]:[]),
    ...(value.raw.precisionText?[{key:'precision',label:t('Source precision'),children:value.raw.precisionText}]:[]),
    ...(value.raw.extentText||value.extent?[{key:'extent',label:t('Extent'),children:value.raw.extentText??t('Source boundary')}]:[]),
  ];
  const reasons=[...new Set(Object.values(value.unknownReasons).filter((reason):reason is string=>typeof reason==='string'&&Boolean(reason)).map(unlocatedReason))];
  return <Space direction="vertical" className="full-width spatial-fact">
    <Descriptions size="small" layout="vertical" column={1} items={items}/>
    {!geometry?<Typography.Text type="secondary"><Tag>{t('Not on the map')}</Tag>{value.unknownReasons.normalization?unlocatedReason(value.unknownReasons.normalization):null}</Typography.Text>:null}
    <div onClick={event=>event.stopPropagation()} onKeyDown={event=>event.stopPropagation()}><Collapse size="small" ghost items={[{key:'reference',label:t('Reference system and limitations'),children:<>
      <Descriptions size="small" layout="vertical" column={1} items={[
        {key:'crs',label:t('Source CRS'),children:value.raw.crs??t('Unknown')},
        {key:'datum',label:t('Source datum'),children:value.raw.datum??t('Unknown')},
        {key:'axes',label:t('Source axis order'),children:value.raw.axisOrder?t(fieldLabel(value.raw.axisOrder)):t('Unknown')},
        {key:'relative',label:t('Relative location'),children:value.raw.relativeLocation??t('Not stated')},
      ]}/>
      <ul>{reasons.map((reason,index)=><li key={index}>{reason}</li>)}</ul>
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
    <Typography.Paragraph type="secondary">{t('RockIngest will check the corrected source values and recompute the location before approval.')}</Typography.Paragraph>
  </Form>;
}
