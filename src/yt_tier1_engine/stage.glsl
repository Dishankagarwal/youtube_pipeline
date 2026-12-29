#version 330
// Signed distance fields for a small virtual product studio. Units are world space.
uniform int shot;
uniform float t, seed;
uniform vec2 resolution;
out vec4 frag;
const vec3 ice=vec3(.12,.74,1.), fire=vec3(1.,.24,.075), gold=vec3(1.,.69,.24);
mat2 rot(float a){ return mat2(cos(a),sin(a),-sin(a),cos(a)); }
float box(vec3 p, vec3 s,float r){
    vec3 q=abs(p)-s+r;
    return length(max(q,0.))+min(max(q.x,max(q.y,q.z)),0.)-r;
}
float panel(vec3 p,vec3 s,float r){
    vec2 q=abs(p.xy)-s.xy+r;
    float d=length(max(q,0.))+min(max(q.x,q.y),0.)-r;
    return max(d,abs(p.z)-s.z);
}
vec2 closer(vec2 a, float d,float id){return d<a.x?vec2(d,id):a;}
float disc(vec3 p,float r,float h){return max(length(p.xy)-r,abs(p.z)-h);}
float ease(float f){return smoothstep(0.,1.,f);}
vec2 phone(vec3 p){
    vec2 d=vec2(panel(p,vec3(.73,1.48,.088),.192),1.);
    d=closer(d,panel(p-vec3(0,0,.09),vec3(.707,1.46,.017),.18),2.);
    d=closer(d,panel(p-vec3(0,0,.11),vec3(.666,1.413,.008),.15),3.);
    d=closer(d,panel(p-vec3(0,1.31,.12),vec3(.176,.049,.007),.047),2.);
    p.y=abs(p.y-.46)-.165;
    return closer(d,box(p-vec3(.731,0,0),vec3(.019,.125,.037),.014),1.);
}
vec2 storage(vec3 p){
    float spread=.225+.084*sin(t*3.14);
    vec3 cell=clamp(round(p/spread),vec3(-3),vec3(3));
    float level=cell.y+3.+(cell.z+3.)*.12;
    float h=shot==2?2.5:6.7;
    if(shot==3)h=6.9-4.*ease(t);
    p-=spread*cell;
    return vec2(box(p,vec3(.098),.019),level<h?(shot==2||shot==3?5.:4.):7.);
}
vec2 model(vec3 p){
    if(shot==0||shot==1)return phone(p);
    if(shot==2){
        float worldSide=p.x; p.x=abs(p.x)-1.24;
        vec2 d=storage(p);
        if(worldSide<0.)d.y=4.;
        return d;
    }
    if(shot==3)return storage(p);
    if(shot==4){
        vec2 d=vec2(panel(p,vec3(1.5,.915,.025),.113),8.);
        d=closer(d,panel(p-vec3(-.95,.05,.03),vec3(.203,.155,.011),.042),6.);
        return d;
    }
    if(shot==9){
        p.z+=.14*sin(p.y*2.+t*3.);
        return vec2(box(p,vec3(.91,1.62,.011),.008)*.94,14.);
    }
    if(shot==10){
        vec2 d=vec2(panel(p,vec3(.74,1.49,.09),.182),1.);
        d=closer(d,panel(p-vec3(0,0,.09),vec3(.72,1.46,.012),.18),15.);
        p.xy-=vec2(-.314,.976);
        d=closer(d,panel(p-vec3(0,0,.13),vec3(.327,.403,.046),.16),1.);
        p.y=abs(p.y)-.194;
        d=closer(d,disc(p-vec3(0,0,.21),.179,.045),2.);
        return closer(d,disc(p-vec3(0,0,.26),.144,.009),16.);
    }
    if(shot==5){
        vec2 d=vec2(box(p+vec3(0,0,.28),vec3(2.2,1.95,.07),.03),9.);
        float gap=.065+.43*sin(t*3.14);
        d=closer(d,box(p,vec3(1.,1.,.078),.042),1.);
        d=closer(d,box(p-vec3(0,0,gap+.11),vec3(.87,.87,.074),.04),2.);
        d=closer(d,box(p-vec3(0,0,gap*2.+.28),vec3(.61,.61,.043),.02),10.);
        p.xy=abs(p.xy);
        if(p.x<p.y)p.xy=p.yx;
        p.y-=clamp(round(p.y/.105),0.,8.)*.105;
        return closer(d,box(p-vec3(1.1,0,-.07),vec3(.16,.026,.05),.015),6.);
    }
    if(shot==6){
        vec2 d=vec2(box(p,vec3(1.38,.814,.43),.12),2.);
        d=closer(d,box(p-vec3(-1.07,0,.4),vec3(.28,.78,.33),.12),7.);
        d=closer(d,box(p-vec3(.15,.83,0),vec3(.49,.22,.35),.09),1.);
        p.x-=.15;
        d=closer(d,disc(p-vec3(0,0,.65),.74,.32),7.);
        p.z-=1.+ease(t)*.34;
        d=closer(d,disc(p,.673,.395),2.);
        d=closer(d,disc(p-vec3(0,0,.39),.628,.012),6.);
        return closer(d,disc(p-vec3(0,0,.403),.605,.012),11.);
    }
    if(shot==7){
        vec2 d=vec2(box(p,vec3(1.48,.62,.89),.104),12.);
        d=closer(d,box(p-vec3(0,-.18,.83),vec3(1.21,.21,.075),.05),2.);
        d=closer(d,box(p-vec3(1.14,.355,.883),vec3(.15,.072,.02),.015),5.);
        p.y+=.18;
        p.yz=rot(-.16)*p.yz;
        return closer(d,box(p-vec3(0,0,.75+ease(t)*1.27),vec3(.88,.012,1.21),.008),13.);
    }
    if(shot==11){
        // A patterned wafer on a rotating inspection chuck.
        vec2 d=vec2(disc(p+vec3(0,0,.18),1.36,.145),1.);
        d=closer(d,disc(p,1.56,.034),2.);
        return closer(d,disc(p-vec3(0,0,.037),1.52,.007),17.);
    }
    // Server rack corridor
    p.x=abs(p.x)-2.3;
    p.z-=clamp(round(p.z/1.24),-9.,3.)*1.24;
    p.y-=clamp(round(p.y/.36),-6.,6.)*.36;
    vec2 d=vec2(box(p,vec3(1.,.164,.57),.025),7.);
    p.z-=clamp(round(p.z/.123),-3.,3.)*.123;
    return closer(d,box(p+vec3(1.,.02,0),vec3(.018,.018,.032),.009),sin(43.*p.y+seed+t*23.)>.8?6.:5.);
}
vec3 surface(vec3 p,float id){
    if(id==1.)return vec3(.59,.68,.74);
    if(id==2.)return vec3(.023,.036,.051);
    if(id==3.){
        vec3 c=mix(vec3(.016,.026,.083),vec3(.15,.21,.42),.5+.35*p.y);
        float fill=shot==0?mix(.22,.993,ease(t*1.52)):.993;
        if(abs(p.x)<.568 && abs(p.y-.56)<.092){
            if((p.x+.568)/1.136>fill)return vec3(.32,.32,.43);
            return p.x<-.12?fire:p.x<.17?gold:ice;
        }
        if(abs(p.x)<.559 && p.y<.31 && p.y>-.87){
            vec2 f=fract(vec2(p.x/.28,(p.y-.31)/.294))-.5;
            float k=floor(p.x/.28)+floor((p.y-.31)/.294)*4.;
            if(length(max(abs(f)-.262,0.))<.127)
                return .58+.39*cos(vec3(.4,2.,4.4)+k+f.y-.4*t);
        }
        if(abs(p.y+1.22)<.021 && abs(p.x)<.233)return vec3(.93);
        if(abs(p.y-.95)<.14 && fill>.9){
            if(abs(p.x)<.031 && abs(p.y-.98)<.077 || length(p.xy-vec2(0,.85))<.032)return fire;
        }
        return c;
    }
    if(id==4.)return fire;
    if(id==5.)return ice;
    if(id==6.)return gold;
    if(id==7.)return vec3(.106,.163,.228);
    if(id==8.){
        if(p.x>.91 && abs(p.y-.38)<.264 && abs(length(vec2(p.x-.75,p.y-.38))-.31)<.10
           && sin(length(vec2(p.x-.75,p.y-.38))*108.)>.15)return vec3(.94);
        if(p.y<-.4 && p.y>-.505 && p.x<.67 && p.x> -1.15 && fract(p.x*9.)>.4)return vec3(.69,.83,.94);
        return mix(vec3(.018,.05,.16),vec3(.097,.53,.66),smoothstep(-1.,1.,p.x+p.y+.15*sin(9.*p.x+6.*p.y)));
    }
    if(id==9.||id==10.){
        vec2 uv=abs(fract(p.xy*vec2(7.,9.))-.5);
        return (id==9.?vec3(.016,.106,.117):vec3(.37,.26,.67))+(uv.x<.06||uv.y<.04?.26*ice:vec3(0));
    }
    if(id==11.){
        float r=length(p.xy-vec2(.15,0));
        return vec3(.017,.037,.06)+ice*.28*exp(-abs(r-.35)*19.)+.18*pow(abs(sin(88.*r)),2.)*vec3(.4,.2,.95);
    }
    if(id==14.){
        if(abs(p.x)<.71){
            if(p.y>.98 && p.y<1.29)return vec3(.07,.36,.38);
            if(p.y<-.96 && p.y>-1.32 && sin(88.*p.x+sin(31.*p.x))>.0)return vec3(.04);
            if(p.y<.77 && p.y>-.71 && fract(p.y*5.)<.27 &&
               (p.x<-.22+.17*sin(floor(p.y*5.)) || p.x>.39))return vec3(.08,.14,.23);
        }
        return vec3(1.,.95,.83);
    }
    if(id==15.)return vec3(.21,.43,.57);
    if(id==16.)return vec3(.035,.068,.15)+ice*.52*exp(-abs(length(vec2(p.x+.314,abs(p.y-.976)-.194))-.091)*80.);
    if(id==17.){
        vec2 cell=fract(p.xy*vec2(8.,5.));
        vec3 film=.46+.36*cos(vec3(1.,3.,5.)+4.*p.x+2.*p.y+3.*t);
        if(cell.x<.044||cell.y<.031)return vec3(.075,.084,.105);
        if(cell.x>.23&&cell.y>.22)film*=.61;
        float stripe=exp(-abs(p.y-3.4*(t-.5))*28.);
        return film+stripe*ice;
    }
    if(id==13. && abs(p.x)<.67 && p.z>1.6 && p.z<2.55)
        return mix(ice,fire,step(.0,p.x))*(.7+.3*sin(p.z*21.));
    return vec3(.86,.91,.95);
}
void main(){
    vec2 uv=(vec2(gl_FragCoord.x,resolution.y-gl_FragCoord.y)*2.-resolution)/resolution.y;
    float side=sin(seed*71.)>0.?1.:-1.;
    float yaw=side*(.74-t*.97),pitch=.26-.22*t,roll=-.19*side;
    if(shot==1||shot==4||shot==6){
        roll+=.14*sin(seed*2.);
        pitch+=.12*cos(seed*3.);
    }
    vec3 target=vec3(0);
    float distance=4.65;
    if(shot==0){distance=2.04+.52*t;target.y=.61;roll=.37;}
    if(shot==2||shot==3){yaw=.46+t*.77;pitch=.43;roll=0.;}
    if(shot==2){yaw=.17-.34*t;distance=5.1;}
    if(shot==4){roll=.33;distance=3.84;pitch=-.21;}
    if(shot==5){pitch=.9;distance=5.3;roll=.18;target.z=.4;}
    if(shot==6){distance=5.3;target.z=.45;}
    if(shot==7){pitch=.55;distance=5.8;target.z=.8;roll=.0;}
    if(shot==8){yaw=0.;pitch=.02;roll=.075-.15*t;distance=3.6-3.3*t;}
    if(shot==9){roll=-.22;pitch=-.17;target.y=.72-1.39*t;distance=3.22;}
    if(shot==10){roll=-.56;pitch=.39;target.y=.77;distance=2.55;}
    if(shot==11){roll=t*1.3+seed;pitch=.82;distance=4.46;yaw=.16-.4*t;}
    vec3 ro=vec3(0,0,distance);
    vec3 rd=normalize(vec3(uv,-2.24));
    rd.xy=rot(roll)*rd.xy;
    ro.yz=rot(-pitch)*ro.yz;rd.yz=rot(-pitch)*rd.yz;
    ro.xz=rot(yaw)*ro.xz;rd.xz=rot(yaw)*rd.xz;
    ro+=target;
    float z=0.;
    vec2 hit;
    vec3 p;
    for(int i=0;i<84;i++){
        p=ro+z*rd;
        hit=model(p);
        if(hit.x<.001||z>18.)break;
        z+=hit.x;
    }
    vec3 c=vec3(.012,.023,.058)+vec3(.07,.27,.4)*exp(-length(uv-vec2(.78,.53))*1.23)
           +vec3(.48,.142,.08)*exp(-length(uv+vec2(1.12,.78))*1.62);
    if(hit.x<.001){
        vec2 e=vec2(.0018,0);
        vec3 n=normalize(vec3(model(p+e.xyy).x-model(p-e.xyy).x,
          model(p+e.yxy).x-model(p-e.yxy).x,model(p+e.yyx).x-model(p-e.yyx).x));
        vec3 r=reflect(rd,n);
        float fres=pow(clamp(1.+dot(rd,n),0.,1.),3.);
        float key=max(0.,dot(n,normalize(vec3(-.6,.82,.65))));
        float occ=clamp(model(p+n*.135).x/.135,.25,1.);
        vec3 color=surface(p,hit.y);
        c=color*(.39+.64*key)*occ+fres*mix(fire,ice,.5+.5*n.x)*.68;
        float strip=exp(-abs(r.x+.23*r.y-.56)*23.)+.7*exp(-abs(r.y+.77)*18.);
        c+=strip*(hit.y==1.||hit.y==11.?.75:.145);
        if(hit.y==3.||hit.y==5.||hit.y==4.)c+=color*.43;
        if(shot==8)c=mix(c,ice*.6,pow(clamp(z/15.,0.,1.),2.));
    }
    c=mix(c,c.bgr,.45*(.5+.5*sin(seed*3.1))*float(hit.x>=.001));
    float grain=fract(sin(dot(gl_FragCoord.xy,vec2(12.9898,78.233)))*43758.5453);
    frag=vec4(pow(max(c,vec3(0)),vec3(.87))+.018*(grain-.5),1.);
}
