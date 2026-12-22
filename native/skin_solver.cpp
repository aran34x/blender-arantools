// MinGW x64: g++ -O3 -std=c++17 -fopenmp -static -shared skin_solver.cpp -o skin_solver.dll
// All arrays belong to the caller. No Blender data is accessed by worker threads.
#include <algorithm>
#include <cmath>
#include <queue>
#include <vector>
#include <omp.h>
using namespace std;
#ifdef _WIN32
#define API extern "C" __declspec(dllexport)
#else
#define API extern "C"
#endif

struct V {
    float x,y,z;
    V operator+(V v) const {return {x+v.x,y+v.y,z+v.z};}
    V operator-(V v) const {return {x-v.x,y-v.y,z-v.z};}
    V operator*(float s) const {return {x*s,y*s,z*s};}
    float dot(V v) const {return x*v.x+y*v.y+z*v.z;}
    float len() const {return sqrtf(dot(*this));}
};
static int workers(int n) {return max(1,min({12,omp_get_num_procs(),n/1024+1}));}

API void segment_dist(int n, int m, const V* x, const V* bones, float* out) {
    #pragma omp parallel for num_threads(workers(n))
    for(int i=0;i<n;++i) {
        for(int j=0;j<m;++j) {
            V a=bones[2*j], ab=bones[2*j+1]-a, p=x[i]-a;
            float t=clamp(p.dot(ab)/max(ab.dot(ab),1e-20f),0.f,1.f);
            out[size_t(i)*m+j]=(p-ab*t).len();
        }
    }
}

// Normalized graph Laplacian. Packed adjacency avoids atomics.
API void laplace(int n,int m,const int* offsets,const int* adj,const float* w,float* out) {
    #pragma omp parallel for num_threads(workers(n))
    for(int i=0;i<n;++i) {
        float* row=out+size_t(i)*m;
        int begin=offsets[i],end=offsets[i+1];
        fill(row,row+m,0.f);
        if(begin==end) continue;
        for(int k=begin;k<end;++k) {
            const float* src=w+size_t(adj[k])*m;
            for(int j=0;j<m;++j) row[j]+=src[j];
        }
        float inv=1.f/(end-begin);
        for(int j=0;j<m;++j) row[j]=w[size_t(i)*m+j]-row[j]*inv;
    }
}

struct Visit {
    float dist;
    int node,bone;
    bool operator<(const Visit& rhs) const {return dist>rhs.dist;}
};

// Multi-label Dijkstra. Once k distinct sources have settled at a node,
// another label cannot outrank them along any continuation of that path.
struct Search {
    int k;
    vector<int> labels,used;
    vector<float> costs;
    priority_queue<Visit> queue;
    Search(int n,int count): k(count),labels(size_t(n)*k,-1),used(n),costs(size_t(n)*k) {}
    void push(int i,int b,float d) {
        if(used[i]>=k) return;
        for(int j=0;j<used[i];++j) if(labels[i*k+j]==b) return;
        queue.push({d,i,b});
    }
    template<class Next> void solve(Next next) {
        while(!queue.empty()) {
            Visit v=queue.top(); queue.pop();
            int i=v.node, a=i*k;
            if(used[i]>=k || find(&labels[a],&labels[a]+used[i],v.bone)!=&labels[a]+used[i]) continue;
            int p=a+used[i]++;
            labels[p]=v.bone; costs[p]=v.dist;
            next(v);
        }
    }
    void write(int i,float* row,int m) const {
        if(!used[i]) return; // disconnected fragment keeps its capsule distances
        fill(row,row+m,INFINITY);
        for(int j=i*k;j<i*k+used[i];++j) row[labels[j]]=costs[j];
    }
};

API int geodesic(int n,int m,int k,const V* x,const int* offsets,const int* adj,
                 const int* seeds,int count,float* dist) try {
    Search s(n,k);
    for(int j=0;j<count;++j) {
        int i=seeds[2*j], b=seeds[2*j+1];
        s.push(i,b,dist[size_t(i)*m+b]);
    }
    s.solve([&](Visit v){
        for(int j=offsets[v.node];j<offsets[v.node+1];++j) {
            int t=adj[j];
            s.push(t,v.bone,v.dist+(x[v.node]-x[t]).len());
        }
    });
    for(int i=0;i<n;++i) s.write(i,dist+size_t(i)*m,m);
    return 0;
} catch(...) {return -1;}

// A sampled triangle shell and exterior flood fill define the traversable
// volume. The one-cell exterior border is never a search node.
API int voxel(int n,int m,int k,const V* x,const V* bones,const int* tris,
              int faces,int resolution,float* dist) try {
    V lo=x[0], hi=x[0];
    for(int i=1;i<n;++i) {
        lo={min(lo.x,x[i].x),min(lo.y,x[i].y),min(lo.z,x[i].z)};
        hi={max(hi.x,x[i].x),max(hi.y,x[i].y),max(hi.z,x[i].z)};
    }
    V span=hi-lo;
    float h=max({span.x,span.y,span.z})/(resolution-1);
    if(!(h>0)) return -2;
    int nx=int(round(span.x/h))+5, ny=int(round(span.y/h))+5, nz=int(round(span.z/h))+5;
    int plane=nx*ny,total=plane*nz;
    vector<unsigned char> cell(total);
    auto grid=[&](V p){
        V v=(p-lo)*(1.f/h);
        auto index=[](float t,int d){return int(round(clamp(t,0.f,float(d-5))))+2;};
        return index(v.x,nx)+index(v.y,ny)*nx+index(v.z,nz)*plane;
    };
    auto center=[&](int i){
        return lo+V{float(i%nx-2),float(i/nx%ny-2),float(i/plane-2)}*h;
    };
    for(int i=0;i<n;++i) cell[grid(x[i])]=1;
    for(int t=0;t<faces;++t) {
        V a=x[tris[t*3]],b=x[tris[t*3+1]],c=x[tris[t*3+2]];
        int steps=1+int(max({(b-a).len(),(c-a).len(),(c-b).len()})*2/h);
        for(int u=0;u<=steps;++u)
            for(int v=0;v<=steps-u;++v)
                cell[grid(a+(b-a)*(float(u)/steps)+(c-a)*(float(v)/steps))]=1;
    }
    vector<int> outside{0}; cell[0]=2;
    for(size_t p=0;p<outside.size();++p) {
        int i=outside[p];
        for(int j:{i-1,i+1,i-nx,i+nx,i-plane,i+plane})
            if(j>=0 && j<total && !cell[j]) {cell[j]=2;outside.push_back(j);}
    }
    vector<int> ids(total,-1),nodes;
    for(int i=0;i<total;++i) if(cell[i]!=2) {
        ids[i]=int(nodes.size());nodes.push_back(i);
    }
    Search s(int(nodes.size()),k);
    for(int b=0;b<m;++b) {
        V a=bones[2*b],d=bones[2*b+1]-a;
        int steps=1+int(min(2048.f,d.len()*2/h));
        int last=-1;
        bool found=false;
        for(int u=0;u<=steps;++u) {
            V p=a+d*(float(u)/steps);
            int i=grid(p);
            if(i!=last && ids[i]>=0 && (center(i)-p).len()<h) {
                s.push(ids[i],b,(center(i)-p).len());found=true;last=i;
            }
        }
        if(!found) {
            int best=0;
            for(int i=1;i<n;++i) if(dist[size_t(i)*m+b]<dist[size_t(best)*m+b]) best=i;
            s.push(ids[grid(x[best])],b,dist[size_t(best)*m+b]);
        }
    }
    s.solve([&](Visit v){
        int i=nodes[v.node];
        for(int dz=-1;dz<=1;++dz) for(int dy=-1;dy<=1;++dy) for(int dx=-1;dx<=1;++dx) {
            int j=ids[i+dx+dy*nx+dz*plane];
            if(j>=0 && j!=v.node) s.push(j,v.bone,v.dist+h*sqrtf(float(dx*dx+dy*dy+dz*dz)));
        }
    });
    for(int i=0;i<n;++i) s.write(ids[grid(x[i])],dist+size_t(i)*m,m);
    return 0;
} catch(...) {return -1;}
