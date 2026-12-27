! Direct driver of the unmodified FLEXPART 11.2 vertical boundary operations (#62).
!
! Two observation levels, both of unmodified routines:
!
!   T  turbulence_mod::turbulence_pbl with prescribed module state and prescribed random
!      numbers. It shows the reflection inside one substep, the icbt sign state and its
!      effect on the following substep and on the following call.
!      turbulence_pbl returns only its last substep. Substep k is therefore observed by a
!      call with ifine = k and dt = k*dtf from the same start state; dtf must stay
!      bit-identical. This is the method of the #500 driver.
!
!   A  advance_mod::advance on a synthetic grid with active turbulence. It shows the
!      surrounding chain: the lower boundary of the deterministic step, the escape above
!      the mixing height, the completion of the interval above the PBL, the return into
!      the PBL and pushpartdown at the uppermost model level. rannumb is zero, so the
!      random start index of advance cannot change the result.
!
! The driver contains no turbulence, boundary or transport formula. Meteorology is
! constant in section A and no horizontal wind acts.
program boundary_oracle
  use par_mod, only: dp
  use com_mod
  use point_mod, only: grid_dx => dx, grid_dy => dy, grid_xlon0 => xlon0, grid_ylat0 => ylat0
  use windfields_mod
  use verttransform_mod, only: verttransform_init, verttransform_ecmwf_heights
  use interpol_mod, only: alloc_interpol
  use random_mod, only: alloc_random
  use particle_mod, only: part, set_z
  use advance_mod, only: advance
  use turbulence_mod, only: hanna, turbulence_pbl, ust, wst, ol, h, zeta, sigw, dsigwdz, tlw
  implicit none
  integer :: unit_t, unit_a, unit_out
  character(len=512) :: argument
  call get_command_argument(1, argument); open(newunit=unit_t, file=trim(argument), status='old')
  call get_command_argument(2, argument); open(newunit=unit_a, file=trim(argument), status='old')
  call get_command_argument(3, argument); open(newunit=unit_out, file=trim(argument), status='new')
  call common_state()
  call section_turbulence(unit_t, unit_out)
  call section_chain(unit_a, unit_out)
  close(unit_out)

contains

  ! Option state of a CTL >= 0.1 Gaussian PBL run, as readoptions_mod.f90:624-653,786-794
  ! derives it for CTL 5, IFINE 4, CBLFLAG 0, LTURBULENCE 1.
  subroutine common_state()
    turbswitch=.true.; cblflag=0; ifine=4; fine=1./real(ifine); ctl=1./5.
    lturbulence=1; lmesoscale_turb=.false.; method=1; mintime=1
  end subroutine common_state

  !***************************************************************************
  ! Section T: the boundary operation inside turbulence_pbl
  !***************************************************************************
  subroutine section_turbulence(unit_in, out)
    integer, intent(in) :: unit_in, out
    integer :: regimes, groups, i, g, step, lane, sub, substeps, steps, lanes, nrand
    integer :: unused
    real :: dt, dtf, rhograd, zts
    real, allocatable :: r_ust(:), r_wst(:), r_ol(:), r_h(:)
    real, allocatable :: z0(:), wp0(:), wp(:), eta(:,:)
    real(dp), allocatable :: z(:)
    integer, allocatable :: regime(:), icbt0(:)
    integer(kind=2), allocatable :: icbt(:)
    character(len=32) :: name

    allocate(part(1))
    rannumb=0.
    read(unit_in,*) regimes, groups
    allocate(r_ust(regimes), r_wst(regimes), r_ol(regimes), r_h(regimes))
    do i=1,regimes
      read(unit_in,*) r_ust(i), r_wst(i), r_ol(i), r_h(i)
    end do
    do g=1,groups
      read(unit_in,*) name, substeps, steps, lanes, dt, rhograd
      allocate(regime(lanes), z0(lanes), wp0(lanes), icbt0(lanes), z(lanes), wp(lanes), &
        icbt(lanes), eta(substeps,lanes))
      do lane=1,lanes
        read(unit_in,*) regime(lane), z0(lane), wp0(lane), icbt0(lane)
      end do
      z=real(z0,dp); wp=wp0; icbt=int(icbt0,kind=2)
      dtf=dt*(1./real(substeps))
      do step=1,steps
        read(unit_in,*) eta
        do lane=1,lanes
          do sub=1,substeps
            ifine=sub; fine=1./real(sub)
            if (real(sub)*dtf*fine.ne.dtf) error stop 'substep length is not preserved'
            rannumb(1:3)=0.; rannumb(4:3+substeps)=eta(:,lane)
            part(1)%turbvel%u=0.; part(1)%turbvel%v=0.; part(1)%turbvel%w=wp(lane)
            part(1)%icbt=icbt(lane)
            call set_z(1, z(lane))
            zts=real(z(lane)); nrand=1
            call set_state(r_ust, r_wst, r_ol, r_h, regime(lane), zts)
            call turbulence_pbl(1, nrand, real(sub)*dtf, zts, 1., rhograd, 0)
            ! sigw, dsigwdz and tlw are the values that the last substep used.
            write(out,'(a,1x,a,3(1x,i0),1x,es23.16,1x,es16.9,1x,i0,3(1x,es16.9))') &
              'T', trim(name), step, lane, sub, part(1)%z, part(1)%turbvel%w, part(1)%icbt, &
              sigw, dsigwdz, tlw
          end do
          z(lane)=part(1)%z; wp(lane)=part(1)%turbvel%w; icbt(lane)=part(1)%icbt
          ! The next call starts with hanna at the new height; its sigw turns the carried
          ! w/sigw into a velocity.
          zts=real(z(lane))
          call set_state(r_ust, r_wst, r_ol, r_h, regime(lane), zts)
          call hanna(zts)
          write(out,'(a,1x,a,2(1x,i0),1x,es16.9)') 'E', trim(name), step, lane, sigw
        end do
      end do
      deallocate(regime, z0, wp0, icbt0, z, wp, icbt, eta)
    end do
    unused=regimes
    deallocate(part, r_ust, r_wst, r_ol, r_h)
  end subroutine section_turbulence

  ! The state that adv_in_pbl (advance_mod.f90:514-552) hands to turbulence_pbl.
  subroutine set_state(r_ust, r_wst, r_ol, r_h, index, height_m)
    real, intent(in) :: r_ust(:), r_wst(:), r_ol(:), r_h(:)
    integer, intent(in) :: index
    real, intent(in) :: height_m
    ust=r_ust(index); wst=r_wst(index); ol=r_ol(index); h=r_h(index)
    zeta=height_m/h
  end subroutine set_state

  !***************************************************************************
  ! Section A: the boundary chain of advance
  !***************************************************************************
  subroutine section_chain(unit_in, out)
    integer, intent(in) :: unit_in, out
    integer :: layers, k, x, m, cases, c, call_index, calls, direction, settling, itime
    real :: a(4), b(4), surface_p, surface_t, surface_td, ignored(3)
    real :: prsh(0:1,0:1,4), rhoh(0:1,0:1,4), conversion(0:1,0:1,4)
    real :: base_ps(2,2), base_tt2(2,2), base_td2(2,2), base_t(4,2,2), base_q(4,2,2)
    real :: h_case, z0, w_ms, ust_case, wst_case, oli_case
    character(len=32) :: name

    read(unit_in,*) layers
    if (layers /= 3) error stop 'requires the existing #118 three-layer input'
    nxmax=2; nymax=2; nx=2; ny=2; nxfield=2; nxmin1=1; nymin1=1
    nuvzmax=4; nwzmax=4; nzmax=4; nuvz=4; nwz=4; nz=4
    numbnests=0; xglobal=.false.; sglobal=.false.; nglobal=.false.
    lcw=.false.; lcwsum=.false.; ipin=0; loutrestart=-1
    grid_dx=1.; grid_dy=1.; grid_xlon0=0.; grid_ylat0=0.
    dxconst=1./111200.; dyconst=1./111200.
    memind(1)=1; memind(2)=2; memind(3)=1
    DRYDEP=.false.; mdomainfill=0
    numthreads=1; nspec=1; maxspec=1
    call alloc_fixedfields
    call alloc_windfields
    call alloc_com
    call alloc_interpol
    call alloc_random(1)
    allocate(part(1),xmass(1,1))
    xmass=1.; density=2500.; dquer=10.; cunningham=1.; vsetaver=-0.01; ishape=0
    do k=1,4
      read(unit_in,*) a(k),b(k)
    end do
    akm=a; bkm=b; akz=0.; bkz=0.; bkz(1)=1.
    do k=2,4
      akz(k)=0.5*(a(k-1)+a(k)); bkz(k)=0.5*(b(k-1)+b(k))
    end do
    aknew=akz; bknew=bkz
    read(unit_in,*) oro(0,0),oro(1,0)
    oro(:,1)=oro(:,0)
    do m=1,2
      do x=1,2
        read(unit_in,*) base_ps(x,m),base_tt2(x,m),base_td2(x,m)
        do k=1,4
          read(unit_in,*) base_t(k,x,m),base_q(k,x,m),ignored
        end do
      end do
    end do
    ! One synthetic column for the whole grid: the vertical boundary, not a remapping proof.
    do m=1,2
      do x=0,1
        surface_p=base_ps(1,1); surface_t=base_tt2(1,1); surface_td=base_td2(1,1)
        tth(x,:,:,m)=spread(base_t(:,1,1),1,2)
        qvh(x,:,:,m)=spread(base_q(:,1,1),1,2)
        ps(x,:,1,m)=surface_p; tt2(x,:,1,m)=surface_t; td2(x,:,1,m)=surface_td
      end do
      if (m==1) call verttransform_init(m)
      call verttransform_ecmwf_heights(1,1,tt2(:,:,1,m),td2(:,:,1,m),ps(:,:,1,m), &
        qvh(:,:,:,m),tth(:,:,:,m),prsh,rhoh,conversion,etauvheight(:,:,:,m),etawheight(:,:,:,m))
    end do
    write(out,'(a,2(1x,es23.16),1x,i0)') 'G', height(nz), height(2), nmixz

    rannumb=0.
    tt=280.; rho=1.; drhodz=0.; tropopause=12000.
    uu=0.; vv=0.
    read(unit_in,*) cases
    do c=1,cases
      read(unit_in,*) name, direction, settling, calls, h_case, z0, w_ms, &
        ust_case, wst_case, oli_case
      ldirect=direction
      lsettling=settling==1
      lsynctime=300*direction
      hmix=h_case; ustar=ust_case; wstar=wst_case; oli=oli_case
      ww=w_ms
      memtime(1)=0; memtime(2)=3600*direction
      call reset_particle(z0)
      itime=0
      do call_index=1,calls
        call advance(itime,1,0)
        write(out,'(a,1x,a,2(1x,i0),1x,es23.16,3(1x,es16.9),2(1x,i0),1x,l1,1x,es16.9)') &
          'A', trim(name), call_index, itime, part(1)%z, part(1)%turbvel%u, &
          part(1)%turbvel%v, part(1)%turbvel%w, part(1)%icbt, part(1)%idt, &
          part(1)%nstop, h
        if (part(1)%nstop) exit
        itime=itime+lsynctime
        part(1)%idt=abs(lsynctime)
      end do
    end do
  end subroutine section_chain

  ! Initial particle state. A negative height is measured downward from height(nz).
  subroutine reset_particle(z0)
    real, intent(in) :: z0
    part(1)%xlon=0.25_dp; part(1)%ylat=0._dp
    if (z0 < 0.) then
      part(1)%z=real(height(nz),dp)+real(z0,dp)
    else
      part(1)%z=real(z0,dp)
    end if
    part(1)%turbvel%u=0.; part(1)%turbvel%v=0.; part(1)%turbvel%w=0.
    part(1)%mesovel%u=0.; part(1)%mesovel%v=0.; part(1)%mesovel%w=0.
    part(1)%icbt=1_2                 ! initialise_mod.f90:705
    part(1)%nstop=.false.; part(1)%alive=.true.; part(1)%settling=0.
    part(1)%npoint=1; part(1)%nclass=1
    part(1)%idt=abs(lsynctime)
  end subroutine reset_particle

end program boundary_oracle
