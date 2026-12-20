import bpy, os, sys, math, numpy as np
from pathlib import Path
D=Path(__file__).resolve().parent
B=bpy.data
C=bpy.context
card=B.objects["Palm Tree Hair Cards"]
tree=B.objects["SummerTree_Base"]
def make(name):
 global g,I,O
 g=B.node_groups.new(name,'GeometryNodeTree')
 I=g.nodes.new('NodeGroupInput');O=g.nodes.new('NodeGroupOutput')
 g.interface.new_socket(name="Geometry",in_out='OUTPUT',socket_type='NodeSocketGeometry')
 return g
def panel(name):
 return g.interface.new_panel(name=name)
def inp(name,kind="Float",val=None,lo=None,hi=None,p=None,desc=''):
 s=g.interface.new_socket(name=name,in_out='INPUT',socket_type='NodeSocket'+kind,parent=p)
 if val is not None:s.default_value=val
 if lo!=None:s.min_value=lo
 if hi!=None:s.max_value=hi
 s.description=desc
 if kind!='Geometry':s.force_non_field=True
 return I.outputs[name]
def link(v,s):
 if isinstance(v,bpy.types.NodeSocket):g.links.new(v,s)
 else:s.default_value=v
def node(typ,inputs={},label='',**opts):
 n=g.nodes.new(typ)
 for k,v in opts.items():setattr(n,k,v)
 n.label=label
 for k,v in inputs.items():link(v,n.inputs[k])
 return n
def op(kind,a,b=0):
 return node('ShaderNodeMath',{0:a,1:b},operation=kind).outputs[0]
def add(a,b):return op('ADD',a,b)
def mul(a,b):return op('MULTIPLY',a,b)
def sub(a,b):return op('SUBTRACT',a,b)
def sat(v):return op('MAXIMUM',0,op('MINIMUM',1,v))
def vec(k,a,b):
 return node('ShaderNodeVectorMath',{0:a,3 if k=='SCALE' else 1:b},operation=k).outputs[1 if k=='DOT_PRODUCT' else 0]
def xyz(x,y,z):return node('ShaderNodeCombineXYZ',{0:x,1:y,2:z}).outputs[0]
def switch(flag,a,b):
 return node('GeometryNodeSwitch',{'Switch':flag,'True':a,'False':b},input_type='GEOMETRY').outputs[0]
def store(geo,name,val,kind='FLOAT_VECTOR'):
 return node('GeometryNodeStoreNamedAttribute',{'Geometry':geo,'Name':name,'Value':val},name,data_type=kind,domain='POINT').outputs[0]
def attr(name,kind='FLOAT_VECTOR'):return node('GeometryNodeInputNamedAttribute',{'Name':name},name,data_type=kind).outputs[0]
def finish(geo):
 link(geo,O.inputs[0]);layout(g)
def layout(graph,subset=None,x=0,y=0):
 nodes=list(graph.nodes) if subset is None else subset
 level={};rows={}
 def col(n):
  if n not in level:level[n]=max([col(l.from_node)+1 for i in n.inputs for l in i.links if l.from_node in nodes]+[0])
  return level[n]
 for n in nodes:
  k=col(n);n.location=(x+242*k,y-rows.get(k,0));n.width=190
  rows[k]=rows.get(k,0)+190+26*sum(i.enabled and not i.hide for i in list(n.inputs)+list(n.outputs))
  n.select=False
def modifier(obj,ng,title):
 m=obj.modifiers.new(title,'NODES');m.node_group=ng;return m
def setval(m,name,val):
 s=next(s for s in m.node_group.interface.items_tree if s.name==name and s.in_out=='INPUT')
 getattr(m.properties.inputs,s.identifier).value=val
 m.id_data.update_tag()
def fibers():
 group=make("Palm | Fibre bundle")
 count=inp('Count','Int',48,1,400);seed=inp('Seed','Int',5,0,100000)
 cx=inp('Centre X',val=.25);cy=inp('Root Y',val=.9)
 span=inp('Spread',val=.35);length=inp('Length',val=.32)
 width=inp('Width',val=.002);variation=inp('Variation',val=.4)
 lean=inp('Lean',val=0.);curl=inp('Curl',val=.04);frizz=inp('Frizz',val=.003)
 taper=inp('Taper',val=.9);fan=inp('Fan',val=.03)
 idx=node("GeometryNodeInputIndex").outputs[0]
 strand=op('FLOOR',op('DIVIDE',idx,41));t=mul(op('MODULO',idx,41),.025)
 def rnd(k):
  n=node('FunctionNodeRandomValue',{'ID':strand,'Seed':add(seed,k)},data_type='FLOAT')
  n.inputs['Min'].default_value=-1;n.inputs['Max'].default_value=1
  return n.outputs[0]
 a=mul(.5,rnd(1));phase=mul(3.14,rnd(2))
 root=add(cx,mul(span,a))
 w=mul(frizz,add(op('SINE',add(phase,mul(t,add(10,mul(5,rnd(11)))))),mul(.27,op('SINE',add(phase,mul(t,29))))))
 drift=mul(t,add(add(lean,mul(fan,a)),mul(.047,rnd(3))))
 tip=mul(mul(curl,rnd(4)),op('POWER',t,3.8))
 x=add(root,add(drift,add(tip,add(w,mul(mul(.021,rnd(5)),op('SINE',mul(t,3.142)))))))
 y=sub(add(cy,mul(.019,rnd(6))),mul(mul(length,add(1,mul(variation,rnd(7)))),sub(t,mul(mul(.125,op('MAXIMUM',rnd(8),0)),op('POWER',t,9)))))
 pos=xyz(sub(x,.5),sub(y,.5),mul(.006,rnd(9)))
 size=mul(mul(width,add(1,mul(.46,rnd(10)))),sub(1,mul(taper,op('POWER',t,1.35))))
 tint=mul(add(.6,mul(.36,rnd(12))),add(.64,mul(.45,t)))
 line=node('GeometryNodeMeshLine',{'Count':mul(count,41)}).outputs[0]
 pts=node('GeometryNodeMeshToPoints',{'Mesh':line,'Position':pos},mode='VERTICES').outputs[0]
 pts=store(pts,'FiberValue',tint,'FLOAT')
 pts=store(pts,'FiberRadius',size,'FLOAT')
 curves=node('GeometryNodePointsToCurves',{'Points':pts,'Curve Group ID':strand,'Weight':t}).outputs[0]
 profile=node('GeometryNodeCurvePrimitiveCircle',{'Resolution':10,'Radius':1.},mode='RADIUS').outputs[0]
 mesh=node('GeometryNodeCurveToMesh',{'Curve':curves,'Profile Curve':profile,'Scale':attr('FiberRadius','FLOAT'),'Fill Caps':True}).outputs[0]
 finish(node('GeometryNodeSetShadeSmooth',{0:mesh},domain='FACE').outputs[0])
 return group
bundle=fibers()
atlas=make('Palm | Hair Atlas')
plane=inp('Card','Geometry')
flat=inp('Use baked card','Bool',False,desc='Switch between live strands and the packed alpha card')
seed=inp('Seed','Int',19,0,99999)
p=panel('Fibres')
shared={k:inp(k,val=d,lo=l,hi=h,p=p) for k,d,l,h in [('Width',.00165,.0001,.008),('Variation',.26,0,.7),('Taper',.95,0,.999),('Curl',.043,0,.13),('Frizz',.003,0,.02)]}
join=node('GeometryNodeJoinGeometry')
for i,(name,count,x,y,w,L,lean,fan) in enumerate([('Upper',68,.251,.902,.318,.302,.001,.02),('Lower',48,.247,.418,.32,.298,-.003,.045),('Tuft',11,.811,.803,.067,.17,.012,.09)]):
 p=panel(name)
 n=node('GeometryNodeGroup',label=name,node_tree=bundle)
 for k,v in shared.items():link(v,n.inputs[k])
 for k,v in [('Count',count),('Centre X',x),('Root Y',y),('Spread',w),('Length',L),('Lean',lean),('Fan',fan)]:
  s=inp(name+' '+k,'Int' if k=='Count' else 'Float',v,1 if k=='Count' else (-.4 if k in ('Lean','Fan') else 0),400 if k=='Count' else 1,p)
  link(s,n.inputs[k])
 link(add(seed,i*132),n.inputs['Seed'])
 link(n.outputs[0],join.inputs[0])
live=join.outputs[0]
def mat(name):
 m=B.materials.new(name);m.use_nodes=True
 return m,m.node_tree,m.node_tree.nodes.get('Principled BSDF')
fiber,nt,bs=mat('Palm | Coir')
att=nt.nodes.new('ShaderNodeAttribute');att.attribute_name='FiberValue';att.location=(-620,200)
r=nt.nodes.new('ShaderNodeValToRGB');r.location=(-390,200)
r.color_ramp.elements[0].color=(.043,.012,.003,1);r.color_ramp.elements[1].color=(.74,.436,.158,1)
nt.links.new(att.outputs['Fac'],r.inputs[0]);nt.links.new(r.outputs[0],bs.inputs['Base Color'])
bs.inputs['Roughness'].default_value=.74
live=node('GeometryNodeSetMaterial',{0:live,'Material':fiber}).outputs[0]
live=node('GeometryNodeTransform',{0:live,'Scale':(26.855436,)*3}).outputs[0]
finish(switch(flat,plane,live))
mod=modifier(card,atlas,'Palm | Hair Atlas')
C.view_layer.update()
ev=card.evaluated_get(C.evaluated_depsgraph_get());me=ev.to_mesh()
print('ATLAS',len(me.vertices),ev.dimensions[:],list(me.attributes.keys()), flush=True)
assert len(me.vertices)>40000
ev.to_mesh_clear()
def sampler():
 ng=make('Palm | Atlas sampler')
 geo=inp('Fibres','Geometry')
 res=inp('Resolution','Int',4096,1,16384)
 row=inp('First Row','Int',0,0,16384)
 idx=node('GeometryNodeInputIndex').outputs[0]
 def coord(a):return mul(26.855436,sub(op('DIVIDE',add(a,.5),res),.5))
 x=coord(op('MODULO',idx,res));y=coord(add(row,op('FLOOR',op('DIVIDE',idx,res))))
 pix=node('GeometryNodeMeshLine',{'Count':mul(res,64)}).outputs[0]
 normal=node('GeometryNodeInputNormal').outputs[0]
 n=node('ShaderNodeSeparateXYZ',{0:normal})
 data=xyz(n.outputs[0],n.outputs[1],attr('FiberValue','FLOAT'))
 ray=node('GeometryNodeRaycast',{'Target Geometry':geo,'Source Position':xyz(x,y,2.),'Ray Direction':(0,0,-1),'Ray Length':4.,'Attribute':data},data_type='FLOAT_VECTOR')
 finish(store(store(pix,'NormalAndTone',ray.outputs['Attribute']),'Alpha',ray.outputs['Is Hit'],'FLOAT'))
 return ng
sam=sampler()
sam.use_fake_user=True
quick='quick' in sys.argv
S=1024 if quick else 4096
def bake():
 tmp=modifier(card,sam,'Atlas output')
 setval(tmp,'Resolution',S)
 img=np.empty((S//2,S//2,4),np.float32)
 for y in range(0,S,64):
  setval(tmp,'First Row',y);C.view_layer.update()
  ev=card.evaluated_get(C.evaluated_depsgraph_get());mesh=ev.data
  result=np.empty((64*S,3),np.float32);mask=np.empty(64*S,np.float32)
  mesh.attributes['NormalAndTone'].data.foreach_get('vector',result.ravel())
  mesh.attributes['Alpha'].data.foreach_get('value',mask)
  rgba=np.column_stack((result,mask)).reshape(32,2,S//2,2,4).mean(axis=(1,3))
  rgba[:,:,:3]/=np.maximum(rgba[:,:,3:],.001)
  img[y//2:y//2+32]=rgba
 card.modifiers.remove(tmp)
 return img
img=bake()
alpha=img[:,:,3];tone=img[:,:,2]
print('BAKE',alpha.mean(),tone.max(),np.std(img[:,:,0]),flush=True)
assert .008<alpha.mean()<.3 and tone.max()>.25 and np.std(img[:,:,0])>.01
def save(name,arr,colour=False):
 n=S//2
 image=B.images.new(name,n,n,alpha=False,float_buffer=False)
 image.colorspace_settings.name='sRGB' if colour else 'Non-Color'
 image.file_format='PNG';image.filepath_raw=str(D/(name+'.png'))
 buf=np.ones((n,n,4),np.float32);buf[:,:,:3]=arr
 image.pixels.foreach_set(buf.ravel());image.update();image.save()
 if image.packed_file:image.unpack(method='REMOVE')
 raw=(D/(name+'.png')).read_bytes()
 image.pack(data=raw,data_len=len(raw))
 assert image.packed_file.size==len(raw)
 return image
A=save('PalmFiber_Alpha',alpha[:,:,None])
normal=np.dstack((img[:,:,:2],np.sqrt(np.clip(1.-(img[:,:,:2]**2).sum(axis=2),0,1))))
rgb=np.array([.043,.012,.003])+tone[:,:,None]*np.array([.697,.424,.155])
# Dilation keeps dark seams out of the color and normal mips.
mask=alpha>0
for j in range(6):
 filled=mask.copy()
 for axis,d in [(0,1),(0,-1),(1,1),(1,-1)]:
  take=(~filled)&np.roll(mask,d,axis)
  normal[take]=np.roll(normal,d,axis)[take]
  rgb[take]=np.roll(rgb,d,axis)[take]
  filled|=take
 mask=filled
N=save('PalmFiber_NormalGL',normal*.5+.5)
rgb[~mask]=(.325,.153,.045)
T=save('PalmFiber_Color',np.where(rgb<.0031308,12.92*rgb,1.055*np.power(rgb,1/2.4)-.055),True)
material,nt,bs=mat('Palm | Cutout fibres')
material.surface_render_method='DITHERED'
bs.inputs['Roughness'].default_value=.76
for image,y,key in [(T,420,'Base Color'),(A,80,'Alpha'),(N,-260,'Normal')]:
 tex=nt.nodes.new('ShaderNodeTexImage');tex.image=image;tex.location=(-730,y);tex.extension='CLIP'
 src=tex.outputs[0]
 if image==N:
  nm=nt.nodes.new('ShaderNodeNormalMap');nm.location=(-350,y)
  nt.links.new(src,nm.inputs['Color']);src=nm.outputs[0]
 nt.links.new(src,bs.inputs[key])
card.data.materials.append(material)
g=atlas
sw=next(n for n in g.nodes if n.type=='SWITCH')
link(node('GeometryNodeSetMaterial',{0:plane,'Material':material}).outputs[0],sw.inputs['True'])
layout(g)
setval(mod,'Use baked card',True);C.view_layer.update()
assert len(card.evaluated_get(C.evaluated_depsgraph_get()).data.vertices)==4
setval(mod,'Use baked card',False)
print("MAPS OK",flush=True)
sys.path.insert(0,str(D.parent.parent))
from arantools import tree_palm as pal, tree_object as tools
m=tree.modifiers[0]
fronds=pal._fronds(tree)
pal._install(m)
print("PALM",m.node_group.name,len(fronds))
def group_edit(group):
 global g,I,O,prev
 g=group;prev=set(g.nodes)
 O=next(n for n in g.nodes if n.type=='GROUP_OUTPUT' and n.is_active_output)
 I=node('NodeGroupInput')
def end_edit(value):
 link(value,O.inputs[0])
 for s in I.outputs:s.hide=not s.is_linked
 x=max(n.location.x+n.width for n in prev)+300
 layout(g,[n for n in g.nodes if n not in prev]+[O],x,0)
def xyzpos():return node('GeometryNodeInputPosition').outputs[0]
def transform(pos,matrix):return node('FunctionNodeTransformPoint',{0:pos,1:matrix}).outputs[0]
def noise_inputs():
 p=panel('Whole palm noise')
 return [inp('Noise strength',val=.115,lo=0,hi=3,p=p),inp('Noise size',val=4.,lo=.05,hi=60,p=p),inp('Noise detail',val=2.,lo=0,hi=8,p=p),inp('Noise seed','Int',13,0,10000,p)]
warp=make('Palm | Continuous noise')
pos=inp('Position','Vector')
for item in g.interface.items_tree:
 if item.name=='Position':item.force_non_field=False
strength,size,detail,seed=noise_inputs()
tex=node('ShaderNodeTexNoise',{'Vector':pos,'Scale':op('DIVIDE',1,size),'Detail':detail,'W':seed,'Roughness':.54},noise_dimensions='4D')
delta=vec('SCALE',vec('SUBTRACT',tex.outputs['Color'],(.5,.5,.5)),mul(2,strength))
g.interface.new_socket(name="Offset",in_out='OUTPUT',socket_type='NodeSocketVector')
g.interface.remove(next(s for s in g.interface.items_tree if s.name=='Geometry'))
link(delta,O.inputs['Offset']);layout(g)
def noise(geo,pos,controls,mat=None):
 n=node('GeometryNodeGroup',label='Trunk space',node_tree=warp)
 for k,v in enumerate([pos]+controls):link(v,n.inputs[k])
 shift=n.outputs['Offset']
 if mat:shift=vec('SUBTRACT',transform(shift,mat),transform((0,0,0),mat))
 return node('GeometryNodeSetPosition',{0:geo,'Offset':shift},'Whole palm noise').outputs[0]
group_edit(m.node_group)
g.name='Palm | Layered Trunk • Crown'
start=O.inputs[0].links[0].from_socket
p=panel('Crown tip')
enabled=inp('Rounded point','Bool',True,p=p)
extent=inp('Tip length',val=6.,lo=.05,hi=30,p=p)
power=inp('Tip shape',val=.56,lo=.25,hi=1.5,p=p)
pos=xyzpos()
samp=node('GeometryNodeSampleCurve',{'Curves':I.outputs['Spine'],'Factor':1.},'Tip axis')
axis=samp.outputs['Tangent']
offset=vec('SUBTRACT',pos,samp.outputs['Position'])
height=vec('DOT_PRODUCT',offset,axis)
radial=vec('SUBTRACT',offset,vec('SCALE',axis,height))
u=sat(add(1,op('DIVIDE',height,extent)))
shrink=sub(1,op('POWER',op('MAXIMUM',0,sub(1,mul(u,u))),power))
# Avoid an unwelded fan of collapsed faces at the last ring.
taper=vec('SCALE',radial,mul(-.965,shrink))
shape=node('GeometryNodeSetPosition',{0:start,'Offset':taper},'Round to the spine').outputs[0]
controls=noise_inputs()
end_edit(noise(switch(enabled,shape,start),pos,controls))
setval(m,'Rounded point',True)
for field in ('Tip length','Tip shape','Noise strength','Noise size','Noise detail','Noise seed'):
 setval(m,field,g.interface.items_tree[field].default_value)
params=['Noise strength','Noise size','Noise detail','Noise seed']
frng=make('Palm | Frond noise')
geo=inp('Frond','Geometry')
trunk=inp('Spine','Object')
nc=noise_inputs()
rel=node('GeometryNodeObjectInfo',{'Object':trunk},transform_space='RELATIVE').outputs['Transform']
inv=node('FunctionNodeInvertMatrix',{0:rel}).outputs[0]
finish(noise(geo,transform(xyzpos(),inv),nc,rel))
for f in fronds:
 fm=modifier(f,frng,'Palm | Shared noise')
 setval(fm,'Spine',tree)
 for name in params:
  src=tools._input_slot(m,name)[0];dst=tools._input_slot(fm,name)[0]
  fc=dst.driver_add('value');dr=fc.driver;dr.type='AVERAGE'
  var=dr.variables.new();var.type='SINGLE_PROP';var.targets[0].id=tree
  var.targets[0].data_path=src.path_from_id('value')
C.view_layer.update()
def coords(o):
 e=o.evaluated_get(C.evaluated_depsgraph_get());me=e.to_mesh()
 a=np.empty(3*len(me.vertices));me.vertices.foreach_get('co',a);e.to_mesh_clear()
 return a.reshape(-1,3)
z=tools.get_mod_input(m,'Noise strength')
print('NOISE',z,flush=True)
a,b=coords(tree),coords(fronds[0])
setval(m,'Noise strength',0.);C.view_layer.update()
a0,b0=coords(tree),coords(fronds[0])
print('deformation',np.abs(a-a0).max(),np.abs(b-b0).max(),flush=True)
assert np.abs(a-a0).max()>0 and np.abs(b-b0).max()>0
setval(m,'Rounded point',False);C.view_layer.update()
print('tip change',np.abs(coords(tree)-a0).max())
assert np.abs(coords(tree)-a0).max()>.1
setval(m,'Rounded point',True);setval(m,'Noise strength',z)
C.view_layer.update()
def add_rebake():
 source=Path(__file__).read_text(encoding="utf-8-sig")
 def section(a,b):return source[source.index(a):source.index(b,source.index(a))]
 script="""# Run in Blender's Text Editor to export the current live GN atlas.
# Replaces the three packed maps and writes PNGs to //PalmFiberMaps.
import bpy, numpy as np
from pathlib import Path
C=bpy.context
B=bpy.data
D=Path(bpy.path.abspath('//PalmFiberMaps'))
D.mkdir(exist_ok=True,parents=True)
S=4096
card=B.objects["Palm Tree Hair Cards"]
mod=card.modifiers["Palm | Hair Atlas"]
sam=B.node_groups['Palm | Atlas sampler']
"""
 script+=section('def modifier(', 'def fibers()')
 script+=section('def bake():','img=bake()')
 script+="""
flat=next(i for i in mod.node_group.interface.items_tree if i.name=='Use baked card')
old=getattr(mod.properties.inputs,flat.identifier).value
setval(mod,'Use baked card',False)
try:
 img=bake()
finally:
 for tmp in list(card.modifiers):
  if tmp.type=='NODES' and tmp.node_group==sam:card.modifiers.remove(tmp)
 setval(mod,'Use baked card',old)
 C.view_layer.update()
"""
 script+=section('alpha=img[:,:,3]',"material,nt,bs=mat(").replace("image=B.images.new(name,n,n,alpha=False,float_buffer=False)","image=B.images[name]\n if tuple(image.size)!=(n,n):image.scale(n,n)").replace("image.pack()","image.pack()").replace("assert .008<alpha.mean()<.3 and tone.max()>.25 and np.std(img[:,:,0])>.01","assert alpha.any(), 'Atlas is empty'")
 compile(script,'Rebake Palm Maps','exec')
 B.texts.new('Rebake Palm Maps.py').write(script)
add_rebake()
print('switches',[(k,tools.get_mod_input(m,k)) for k in (pal.RIDGES,pal.SHELLS,pal.FINAL)])
for obj in C.selected_objects:obj.select_set(False)
card.hide_set(False);card.select_set(True);C.view_layer.objects.active=card
from mathutils import Quaternion
for area in C.screen.areas:
 if area.type=='VIEW_3D':
  space=area.spaces.active
  rv=space.region_3d
  rv.view_rotation=Quaternion((1,0,0,0));rv.view_location=card.matrix_world.translation
  rv.view_perspective='ORTHO';rv.view_distance=24
  space.overlay.show_wireframes=False
  space.overlay.show_outline_selected=False
  space.shading.type='MATERIAL'
 elif area.type=='PROPERTIES':
  area.spaces.active.context='MODIFIER'
 elif area.type=='IMAGE_EDITOR':
  area.spaces.active.image=A
C.preferences.filepaths.save_version=0
C.view_layer.update()
print('DATA',card.name,tree.name)
bpy.ops.wm.save_as_mainfile(filepath=str(D/'Hero_Area_Trees_PalmGN.blend'),compress=True,relative_remap=True,copy=True)
