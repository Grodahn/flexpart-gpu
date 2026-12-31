# Own binary32 calculation of the A rows escape/escape-slow from turbulence_mod.f90 (neutral), eta = 0.
import numpy as np
f=np.float32
def coef(z,ust):
    corr=z/ust
    s=f(1.3)*ust*np.exp(f(-2e-4)*corr); d=f(-2e-4)*s; s=s+f(1e-2)
    t=f(.5)*z/s/(f(1)+f(1.5e-3)*corr)
    return s,d,max(f(30),t)
def coef_short(z,ust):
    s=f(1.3)*np.exp(f(-2e-4)*z/ust); d=f(-2e-4)*s; s=s*ust+f(1e-2)
    t=f(.5)*z/s/(f(1)+f(1.5e-3)*z/ust)
    return s,d,max(f(30),t)
def run(n,z=f(795),ust=f(.5),h=f(800),dt=f(300)):
    fine=f(1)/f(n); dtf=dt*fine; s,d,t=coef(z,ust); r=dtf/t; wp=f(0); sign=f(1)
    for i in range(n):
        if r<f(.5): wp=((f(1)-r)*wp+dtf*d)*sign
        else:
            rw=np.exp(-r); wp=(rw*wp+t*(f(1)-rw)*d)*sign
        delz=wp*s*dtf; z0=z
        assert -z<=delz<=h-z
        z=z+delz; sign=f(1)
        if i<n-1: s,d,t=coef_short(z0,ust)
    # next idt = int(min(tlw, h/max(2|w sigw|,1e-5), .5/|dsigwdz|)*ctl), advance_mod.f90:557
    idt=int(min(t,h/max(2*abs(wp*s),f(1e-5)),f(.5)/abs(d))*f(.2))
    return z,wp,idt
for n in (1,2,3,4):
    z,wp,idt=run(n); print(n,"substeps: escape %.6f escape-slow %.6f w/sigw %.9g idt %d"%(float(z)+150,float(z)+300*float(f(.0500000007)),wp,idt))
print("rows: escape 942.638061523 escape-slow 807.638062477 w/sigw -0.01630238816 idt 48")
