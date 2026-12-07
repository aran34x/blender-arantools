/* The Physics Pass' loose-parts simulation (muscle_core.Secondary.step and
 * the per-frame loop of muscle_sim.secondary_steps), in C for speed. The
 * Python version stays the reference and the fallback: keep both in step.
 *
 * Build (Windows, mingw-w64):
 *   gcc -O2 -shared -static -o physics_sim.dll physics_sim.c
 * Loaded with ctypes by muscle_sim._native(); every array is a C-contiguous
 * float64 / int32 numpy array. Quaternions are (w, x, y, z).
 */
#include <math.h>

#ifdef _WIN32
#define EXPORT __declspec(dllexport)
#else
#define EXPORT
#endif

#define LIMIT_STOP 0.5   /* muscle_core.LIMIT_STOP */
#define LIMIT_K 80.0     /* muscle_core.LIMIT_K */
#define LIMIT_GIVE 0.2   /* muscle_core.LIMIT_GIVE */

/* muscle_core._soft: share of an overshoot o taken back this substep */
static double soft(double o, double s0) {
    if (o <= 0.0) return 0.0;
    double f = 1.0 - LIMIT_GIVE / o;
    return f > s0 ? f : s0;
}

typedef double V3[3];
typedef double Q4[4];

static void qmul(const double *a, const double *b, double *o) {
    double w = a[0]*b[0] - a[1]*b[1] - a[2]*b[2] - a[3]*b[3];
    double x = a[0]*b[1] + a[1]*b[0] + a[2]*b[3] - a[3]*b[2];
    double y = a[0]*b[2] - a[1]*b[3] + a[2]*b[0] + a[3]*b[1];
    double z = a[0]*b[3] + a[1]*b[2] - a[2]*b[1] + a[3]*b[0];
    o[0] = w; o[1] = x; o[2] = y; o[3] = z;
}

static void qconj(const double *a, double *o) {
    o[0] = a[0]; o[1] = -a[1]; o[2] = -a[2]; o[3] = -a[3];
}

static void qnorm(double *q) {
    double n = sqrt(q[0]*q[0] + q[1]*q[1] + q[2]*q[2] + q[3]*q[3]);
    if (n > 0.0) { q[0] /= n; q[1] /= n; q[2] /= n; q[3] /= n; }
    else { q[0] = 1.0; q[1] = q[2] = q[3] = 0.0; }
}

/* q @ v */
static void qrot(const double *q, const double *v, double *o) {
    double tx = 2.0 * (q[2]*v[2] - q[3]*v[1]);
    double ty = 2.0 * (q[3]*v[0] - q[1]*v[2]);
    double tz = 2.0 * (q[1]*v[1] - q[2]*v[0]);
    o[0] = v[0] + q[0]*tx + (q[2]*tz - q[3]*ty);
    o[1] = v[1] + q[0]*ty + (q[3]*tx - q[1]*tz);
    o[2] = v[2] + q[0]*tz + (q[1]*ty - q[2]*tx);
}

static void qrot_inv(const double *q, const double *v, double *o) {
    double c[4];
    qconj(q, c);
    qrot(c, v, o);
}

static void cross(const double *a, const double *b, double *o) {
    double x = a[1]*b[2] - a[2]*b[1];
    double y = a[2]*b[0] - a[0]*b[2];
    double z = a[0]*b[1] - a[1]*b[0];
    o[0] = x; o[1] = y; o[2] = z;
}

static double dot3(const double *a, const double *b) {
    return a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
}

static double len3(const double *a) { return sqrt(dot3(a, a)); }

/* Blender's interp_qt_qtqt (mathutils Quaternion.slerp) after _slerp's
 * shortest-way flip of b */
static void slerp(const double *a, const double *b_in, double t, double *o) {
    double b[4] = {b_in[0], b_in[1], b_in[2], b_in[3]};
    double d = a[0]*b[0] + a[1]*b[1] + a[2]*b[2] + a[3]*b[3];
    if (d < 0.0) { b[0] = -b[0]; b[1] = -b[1]; b[2] = -b[2]; b[3] = -b[3]; d = -d; }
    double s1, s2;
    if (1.0 - d > 0.0001) {
        double om = acos(d), so = sin(om);
        s1 = sin((1.0 - t) * om) / so;
        s2 = sin(t * om) / so;
    } else {
        s1 = 1.0 - t;
        s2 = t;
    }
    for (int i = 0; i < 4; i++) o[i] = s1 * a[i] + s2 * b[i];
}

/* world rotation vector taking q to qt */
static void rot_error(const double *qt, const double *q, double *o) {
    double c[4], d[4];
    qconj(q, c);
    qmul(qt, c, d);
    if (d[0] < 0.0) { d[0] = -d[0]; d[1] = -d[1]; d[2] = -d[2]; d[3] = -d[3]; }
    double s = sqrt(d[1]*d[1] + d[2]*d[2] + d[3]*d[3]);
    if (s < 1e-12) { o[0] = o[1] = o[2] = 0.0; return; }
    double ang = 2.0 * atan2(s, d[0]);
    o[0] = d[1] * ang / s; o[1] = d[2] * ang / s; o[2] = d[3] * ang / s;
}

/* angle (-pi..pi) of q's twist about the unit axis a */
static double about(const double *q, const double *a) {
    double s = q[1]*a[0] + q[2]*a[1] + q[3]*a[2], w = q[0];
    if (w < 0.0) { s = -s; w = -w; }
    return 2.0 * atan2(s, w);
}

/* Quaternion(axis, angle) */
static void qaxis(const double *a, double ang, double *o) {
    double sh = sin(0.5 * ang);
    o[0] = cos(0.5 * ang); o[1] = a[0]*sh; o[2] = a[1]*sh; o[3] = a[2]*sh;
}

/* ------------------------------------------------------------------ */

typedef struct {
    int B, J;
    const double *m, *inv_m, *I, *inv_I;
    double *x, *q, *v, *w, *xp, *qp;
    const int *kin;                 /* B: 1 = kinematic */
    const int *jp, *jc;
    const double *rp, *rc;
    const double *omega, *zeta;
    double *k, *max_tau, *I_sub;    /* J, set per frame */
    const int *sub_start, *sub_len, *sub_idx;
} Sim;

static void iI(const Sim *s, int b, const double *vec, double *o) {
    double l[3];
    const double *q = s->q + 4*b, *ii = s->inv_I + 3*b;
    qrot_inv(q, vec, l);
    l[0] *= ii[0]; l[1] *= ii[1]; l[2] *= ii[2];
    qrot(q, l, o);
}

static double gen_w(const Sim *s, int b, const double *r, const double *n) {
    double rn[3], t[3];
    cross(r, n, rn);
    iI(s, b, rn, t);
    return s->inv_m[b] + dot3(rn, t);
}

static void rotate(Sim *s, int b, const double *a) {
    double *q = s->q + 4*b;
    double p[4] = {0.0, a[0], a[1], a[2]}, dq[4];
    qmul(p, q, dq);
    for (int i = 0; i < 4; i++) q[i] += 0.5 * dq[i];
    qnorm(q);
}

static void positional(Sim *s, int b1, int b2, const double *r1,
                       const double *r2, const double *corr) {
    double c = len3(corr);
    if (c < 1e-12) return;
    double n[3] = {corr[0]/c, corr[1]/c, corr[2]/c};
    double w = gen_w(s, b1, r1, n) + gen_w(s, b2, r2, n);
    if (w <= 0.0) return;
    double dl = c / w;
    double p[3] = {n[0]*dl, n[1]*dl, n[2]*dl}, t[3], a[3];
    for (int i = 0; i < 3; i++) s->x[3*b1+i] += p[i] * s->inv_m[b1];
    cross(r1, p, t); iI(s, b1, t, a); rotate(s, b1, a);
    for (int i = 0; i < 3; i++) s->x[3*b2+i] -= p[i] * s->inv_m[b2];
    cross(r2, p, t); iI(s, b2, t, a);
    a[0] = -a[0]; a[1] = -a[1]; a[2] = -a[2];
    rotate(s, b2, a);
}

static void pivot(const Sim *s, int j, double *o) {
    int p = s->jp[j];
    qrot(s->q + 4*p, s->rp + 3*j, o);
    o[0] += s->x[3*p]; o[1] += s->x[3*p+1]; o[2] += s->x[3*p+2];
}

static void turn(Sim *s, int j, const double *phi, const double *pv) {
    double ang = len3(phi);
    if (ang < 1e-12) return;
    double sh = sin(0.5 * ang) / ang;
    double R[4] = {cos(0.5 * ang), phi[0]*sh, phi[1]*sh, phi[2]*sh};
    for (int n = 0; n < s->sub_len[j]; n++) {
        int b = s->sub_idx[s->sub_start[j] + n];
        double d[3], r[3], nq[4];
        for (int i = 0; i < 3; i++) d[i] = s->x[3*b+i] - pv[i];
        qrot(R, d, r);
        for (int i = 0; i < 3; i++) s->x[3*b+i] = pv[i] + r[i];
        qmul(R, s->q + 4*b, nq);
        qnorm(nq);
        for (int i = 0; i < 4; i++) s->q[4*b+i] = nq[i];
    }
}

static void spin(Sim *s, int j, const double *dw, const double *pv) {
    for (int n = 0; n < s->sub_len[j]; n++) {
        int b = s->sub_idx[s->sub_start[j] + n];
        double d[3], c[3];
        for (int i = 0; i < 3; i++) {
            s->w[3*b+i] += dw[i];
            d[i] = s->x[3*b+i] - pv[i];
        }
        cross(dw, d, c);
        for (int i = 0; i < 3; i++) s->v[3*b+i] += c[i];
    }
}

static void attach(Sim *s, int iters) {
    for (int it = 0; it < iters; it++) {
        for (int j = 0; j < s->J; j++) {
            int p = s->jp[j], c = s->jc[j];
            double rpw[3], rcw[3], corr[3];
            qrot(s->q + 4*p, s->rp + 3*j, rpw);
            qrot(s->q + 4*c, s->rc + 3*j, rcw);
            for (int i = 0; i < 3; i++)
                corr[i] = (s->x[3*p+i] + rpw[i]) - (s->x[3*c+i] + rcw[i]);
            positional(s, c, p, rcw, rpw, corr);
        }
    }
}

/* One frame: update the muscles' inertia, then nsub substeps.
 * tgt0 / tgt1: J*4 keyed relative rotations at the frame and the next,
 * tw: J*3 the keyed relative spin. kx0/kq0, kx1/kq1: B*3 / B*4 the corrected
 * pose at the frame and the next (used for kinematic and held bodies).
 * hold0 / hold1: B, how much a body is held onto that pose (0 .. 1).
 * Joint limits (muscle_core.limit_rotation), per joint: ltype 0 none,
 * 1 hinge, 2 twist; laxis (3), lr0 (4, hinge rest), lcone (twist swing),
 * llo / lhi (this frame's range). pdamp: passive damping (1/s) per joint.
 * sup0 / sup1: how much of the body the floor carries. */
EXPORT void sim_frame(
    int B, int J, int nsub, double h, double grav, double power, int iters,
    const double *m, const double *inv_m, const double *I, const double *inv_I,
    double *x, double *q, double *v, double *w, double *xp, double *qp,
    const int *kin, const int *jp, const int *jc, const double *rp,
    const double *rc, const double *omega, const double *zeta,
    double *k, double *max_tau, double *I_sub,
    const int *sub_start, const int *sub_len, const int *sub_idx,
    const double *tgt0, const double *tgt1, const double *tw,
    const double *kx0, const double *kq0, const double *kx1, const double *kq1,
    const double *hold0, const double *hold1,
    const int *ltype, const double *laxis, const double *lr0,
    const double *lcone, const double *llo, const double *lhi,
    const double *pdamp, double sup0, double sup1)
{
    Sim S = {B, J, m, inv_m, I, inv_I, x, q, v, w, xp, qp, kin, jp, jc, rp,
             rc, omega, zeta, k, max_tau, I_sub, sub_start, sub_len, sub_idx};
    Sim *s = &S;
    /* muscles: stiffness from the inertia they swing, now */
    for (int j = 0; j < J; j++) {
        double pv[3], Is = 0.0;
        pivot(s, j, pv);
        for (int n = 0; n < sub_len[j]; n++) {
            int b = sub_idx[sub_start[j] + n];
            double d[3] = {x[3*b]-pv[0], x[3*b+1]-pv[1], x[3*b+2]-pv[2]};
            Is += m[b] * dot3(d, d) + (I[3*b] + I[3*b+1] + I[3*b+2]) / 3.0;
        }
        I_sub[j] = Is > 1e-6 ? Is : 1e-6;
        k[j] = omega[j] * omega[j] * I_sub[j];
        max_tau[j] = power < 5.0 ? power * k[j] : 1e30;
    }
    double h2 = h * h;
    for (int st = 1; st <= nsub; st++) {
        double t = (double)st / nsub;
        double sp = sup0 + (sup1 - sup0) * t;
        double felt = 1.0 - (sp < 0.0 ? 0.0 : sp > 1.0 ? 1.0 : sp);
        double gz = -grav * felt;
        /* integrate the loose parts; the kinematic ones onto their pose */
        for (int b = 0; b < B; b++) {
            double *bx = x + 3*b, *bq = q + 4*b, *bv = v + 3*b, *bw = w + 3*b;
            if (kin[b]) {
                double x0[3] = {bx[0], bx[1], bx[2]}, q0[4], c[4], dq[4];
                for (int i = 0; i < 4; i++) q0[i] = bq[i];
                for (int i = 0; i < 3; i++)
                    bx[i] = kx0[3*b+i] + (kx1[3*b+i] - kx0[3*b+i]) * t;
                slerp(kq0 + 4*b, kq1 + 4*b, t, bq);
                for (int i = 0; i < 3; i++) bv[i] = (bx[i] - x0[i]) / h;
                qconj(q0, c);
                qmul(bq, c, dq);
                double sg = dq[0] >= 0.0 ? 1.0 : -1.0;
                for (int i = 0; i < 3; i++) bw[i] = sg * dq[i+1] * 2.0 / h;
                continue;
            }
            for (int i = 0; i < 3; i++) xp[3*b+i] = bx[i];
            for (int i = 0; i < 4; i++) qp[4*b+i] = bq[i];
            bv[2] += gz * h;
            for (int i = 0; i < 3; i++) bx[i] += bv[i] * h;
            double wl[3], Iw[3], tau[3], a[3];
            qrot_inv(bq, bw, wl);
            for (int i = 0; i < 3; i++) Iw[i] = I[3*b+i] * wl[i];
            cross(wl, Iw, tau);
            for (int i = 0; i < 3; i++) wl[i] += -tau[i] * inv_I[3*b+i] * h;
            qrot(bq, wl, bw);
            for (int i = 0; i < 3; i++) a[i] = bw[i] * h;
            rotate(s, b, a);
        }
        /* muscles: the part beyond the joint turns about it */
        for (int j = 0; j < J; j++) {
            if (k[j] <= 0.0) continue;
            double tg[4], pt[4], err[3], pv[3], phi[3];
            slerp(tgt0 + 4*j, tgt1 + 4*j, t, tg);
            qmul(q + 4*jp[j], tg, pt);
            rot_error(pt, q + 4*jc[j], err);
            double th = len3(err);
            if (th < 1e-9) continue;
            double dl = th / (1.0 / I_sub[j] + 1.0 / (k[j] * h2));
            if (dl > max_tau[j] * h2) dl = max_tau[j] * h2;
            double f = dl / (th * I_sub[j]);
            phi[0] = err[0]*f; phi[1] = err[1]*f; phi[2] = err[2]*f;
            pivot(s, j, pv);
            turn(s, j, phi, pv);
        }
        /* joints: the parts stay attached */
        attach(s, iters);
        /* joint limits (parent first): the part beyond turns back in range */
        int limited = 0;
        double stop[J > 0 ? J : 1];       /* how hard a range end stops it */
        for (int j = 0; j < J; j++) stop[j] = 0.0;
        double s0 = 1.0 - exp(-LIMIT_K * h);
        for (int j = 0; j < J; j++) {
            if (!ltype[j]) continue;
            const double *ax = laxis + 3*j, *r0 = lr0 + 4*j;
            double *qpj = q + 4*jp[j], *qcj = q + 4*jc[j];
            double cp[4], R[4], qn[4], t1[4], t2[4];
            qconj(qpj, cp);
            qmul(cp, qcj, R);
            if (ltype[j] == 1) {                          /* hinge */
                double c0[4], D[4], H[4];
                qconj(r0, c0);
                qmul(R, c0, D);
                double a0 = about(D, ax), a = a0;
                if (a < llo[j]) a = llo[j];
                if (a > lhi[j]) a = lhi[j];
                double o = fabs(a0 - a);
                a = a0 - (a0 - a) * soft(o, s0);
                if (o > 0.0) stop[j] = o < LIMIT_GIVE ? o / LIMIT_GIVE : 1.0;
                qaxis(ax, a, H);
                qmul(qpj, H, t1);
                qmul(t1, r0, qn);
            } else {                                      /* twist (+ cone) */
                double tg[4], ct[4], E[4], Tw[4], cTw[4], sw[4], Cq[4];
                slerp(tgt0 + 4*j, tgt1 + 4*j, t, tg);
                qconj(tg, ct);
                qmul(ct, R, E);
                double tau = about(E, ax), cc = tau;
                if (cc < llo[j]) cc = llo[j];
                if (cc > lhi[j]) cc = lhi[j];
                qaxis(ax, tau, Tw);
                qconj(Tw, cTw);
                qmul(E, cTw, sw);
                if (sw[0] < 0.0) { sw[0] = -sw[0]; sw[1] = -sw[1]; sw[2] = -sw[2]; sw[3] = -sw[3]; }
                double ang = 2.0 * acos(sw[0] < 1.0 ? sw[0] : 1.0);
                double ot = fabs(tau - cc);
                double oc = ang > lcone[j] ? ang - lcone[j] : 0.0;
                if (ot <= 0.0 && oc <= 0.0) continue;
                double ov = ot > oc ? ot : oc;
                stop[j] = ov < LIMIT_GIVE ? ov / LIMIT_GIVE : 1.0;
                if (oc > 0.0) {
                    double id[4] = {1.0, 0.0, 0.0, 0.0}, s2[4];
                    slerp(id, sw, (ang - oc * soft(oc, s0)) / ang, s2);
                    for (int i = 0; i < 4; i++) sw[i] = s2[i];
                }
                cc = tau - (tau - cc) * soft(ot, s0);
                qaxis(ax, cc, Cq);
                qmul(qpj, tg, t1);
                qmul(t1, sw, t2);
                qmul(t2, Cq, qn);
            }
            double err[3], pv[3];
            rot_error(qn, qcj, err);
            if (len3(err) < 1e-9) continue;
            pivot(s, j, pv);
            turn(s, j, err, pv);
            limited = 1;
        }
        /* ... and attached again (the attachment has the last word) */
        if (limited) attach(s, iters);
        /* held bodies (a leg on a planted foot) onto the corrected pose */
        for (int b = 0; b < B; b++) {
            if (kin[b]) continue;
            double a = hold0[b] + (hold1[b] - hold0[b]) * t;
            if (a <= 0.0) continue;
            double tx[3], tq[4];
            for (int i = 0; i < 3; i++)
                tx[i] = kx0[3*b+i] + (kx1[3*b+i] - kx0[3*b+i]) * t;
            slerp(kq0 + 4*b, kq1 + 4*b, t, tq);
            if (a >= 1.0) {
                for (int i = 0; i < 3; i++) x[3*b+i] = tx[i];
                for (int i = 0; i < 4; i++) q[4*b+i] = tq[i];
            } else {
                double nq[4];
                for (int i = 0; i < 3; i++) x[3*b+i] += (tx[i] - x[3*b+i]) * a;
                slerp(q + 4*b, tq, a, nq);
                for (int i = 0; i < 4; i++) q[4*b+i] = nq[i];
            }
        }
        /* velocities from the move */
        for (int b = 0; b < B; b++) {
            if (kin[b]) continue;
            double c[4], dq[4];
            for (int i = 0; i < 3; i++) v[3*b+i] = (x[3*b+i] - xp[3*b+i]) / h;
            qconj(qp + 4*b, c);
            qmul(q + 4*b, c, dq);
            double sg = dq[0] >= 0.0 ? 1.0 : -1.0;
            for (int i = 0; i < 3; i++) w[3*b+i] = sg * dq[i+1] * 2.0 / h;
        }
        /* muscle damping toward the keyed relative spin */
        for (int j = 0; j < J; j++) {
            if ((zeta[j] <= 0.0 || omega[j] <= 0.0) && pdamp[j] <= 0.0 && stop[j] <= 0.0)
                continue;
            int p = jp[j], c = jc[j];
            double tw_w[3], rel[3], pv[3], dw[3];
            qrot(q + 4*p, tw + 3*j, tw_w);
            for (int i = 0; i < 3; i++) rel[i] = w[3*c+i] - w[3*p+i] - tw_w[i];
            double e = len3(rel);
            if (e < 1e-9) continue;
            double f = 2.0 * zeta[j] * omega[j] * h;
            if (f > 1.0) f = 1.0;
            double dl = f * e * I_sub[j];
            if (dl > max_tau[j] * h) dl = max_tau[j] * h;
            /* at least the passive damping (tissue, muscle or not) */
            double fp = pdamp[j] * h;
            if (fp > 1.0) fp = 1.0;
            if (fp * e * I_sub[j] > dl) dl = fp * e * I_sub[j];
            /* past a range end the ligaments stop it there (no whirling round
             * it), the harder the further past */
            double ds = LIMIT_STOP * stop[j] * e * I_sub[j];
            if (ds > dl) dl = ds;
            double sc = -dl / (e * I_sub[j]);
            dw[0] = rel[0]*sc; dw[1] = rel[1]*sc; dw[2] = rel[2]*sc;
            pivot(s, j, pv);
            spin(s, j, dw, pv);
        }
    }
}
