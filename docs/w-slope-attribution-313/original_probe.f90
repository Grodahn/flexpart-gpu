program w_slope_313_probe
  ! Drive the unmodified FLEXPART 11.2 non-ETA routines with substituted operands (#313).
  ! Only routine inputs and driver-owned module state change; no routine is copied or edited.
  ! Stream layout: docs/w-slope-attribution-313/attribute.py (decode_original).
  use par_mod, only: numpf, pi180
  use com_mod, only: path, length, ideltas, nxshift, numbnests, nxmaxn, nymaxn, lprecint, ipin, loutrestart, lcw
  use windfields_mod, only: gridcheck_ecmwf, readwind_ecmwf, wfname, nxmax, nymax, nxfield, ny, &
    nuvz, nwz, nz, nuvzmax, nwzmax, nzmax, ps, tt2, td2, qvh, tth, etauvheight, etawheight, &
    height, uu, vv, ww, dxconst, dyconst, dx, dy, ylat0
  use qvsat_mod, only: ew
  use verttransform_mod, only: verttransform_ecmwf, verttransform_ecmwf_heights, verttransform_ecmwf_windfields
  implicit none
  integer, parameter :: slot=1, levels=138, cells=12, columns=4, roles=2
  character(len=10), parameter :: members(3)=['1994102321','1994102400','1994102403']
  ! Geometry cells in support.json order; centres(:) are the wind columns inside that list.
  integer, parameter :: gx(cells)=[23,23,24,24,24,24,25,25,25,25,26,26]
  integer, parameter :: gy(cells)=[20,21,19,20,21,22,19,20,21,22,20,21]
  integer, parameter :: centres(columns)=[4,5,8,9]
  integer, parameter :: offsets(5)=[0,1,-1,2,-2]
  character(len=1024) :: input_dir, operand_dir, output_dir
  integer :: member, stream, c, k, s, variant
  real :: physical_dx, physical_dy, original_height(levels), cosine(2)
  real, allocatable :: u(:,:,:), v(:,:,:), w(:,:,:), pv(:,:,:), pressure(:,:,:), rho(:,:,:), derivative(:,:,:)
  real, allocatable :: still(:,:,:), t_in(:,:,:), q_in(:,:,:), t2_in(:,:), td_in(:,:), z_out(:,:,:), scratch(:,:,:)
  ! Staged operands: role 1 original, role 2 candidate.
  real :: target(levels,roles), z(levels,cells,roles), winds(levels,3,columns,roles)
  real :: thermo(4+7*levels,cells), z_thermo(levels,cells,4), lines(levels,8), forced(levels,6)

  call get_command_argument(1, input_dir)
  call get_command_argument(2, operand_dir)
  call get_command_argument(3, output_dir)
  if (len_trim(output_dir)==0 .or. numpf/=1) error stop 'invalid oracle arguments'
  ideltas=1; nxshift=0; numbnests=0; nxmaxn=0; nymaxn=0
  ipin=0; loutrestart=-1; lcw=.false.
  path(3)=trim(input_dir)//'/'
  length(3)=len_trim(path(3))
  allocate(wfname(size(members)))
  do member=1,size(members)
    wfname(member)=members(member)//'/complete.grib'
  enddo
  call gridcheck_ecmwf
  if (nxfield/=65 .or. ny/=41 .or. nxmax/=65 .or. nymax/=41 .or. &
      nuvz/=levels .or. nwz/=levels .or. nz/=levels .or. lprecint) error stop 'unexpected ERA5 reader layout'
  allocate(u(0:nxmax-1,0:nymax-1,nuvzmax), v(0:nxmax-1,0:nymax-1,nuvzmax), &
    w(0:nxmax-1,0:nymax-1,nwzmax), pv(0:nxmax-1,0:nymax-1,nuvzmax), still(0:nxmax-1,0:nymax-1,nwzmax), &
    pressure(0:nxmax-1,0:nymax-1,nuvzmax), rho(0:nxmax-1,0:nymax-1,nuvzmax), &
    derivative(0:nxmax-1,0:nymax-1,nzmax), t_in(0:nxmax-1,0:nymax-1,nuvzmax), &
    q_in(0:nxmax-1,0:nymax-1,nuvzmax), t2_in(0:nxmax-1,0:nymax-1), td_in(0:nxmax-1,0:nymax-1), &
    z_out(0:nxmax-1,0:nymax-1,nuvzmax), scratch(0:nxmax-1,0:nymax-1,nuvzmax))
  pv=0.; still=0.
  physical_dx=dxconst; physical_dy=dyconst

  do member=1,size(members)
    open(newunit=stream,file=trim(operand_dir)//'/'//members(member)//'.operands.f32', &
      status='old',access='stream',form='unformatted',action='read')
    do s=1,roles
      read(stream) target(:,s),z(:,:,s),winds(:,:,:,s)
    enddo
    close(stream)
    open(newunit=stream,file=trim(operand_dir)//'/'//members(member)//'.thermo.f32', &
      status='old',access='stream',form='unformatted',action='read')
    read(stream) thermo
    close(stream)

    call readwind_ecmwf(member,slot,u,v,w)
    call verttransform_ecmwf(slot,u,v,w,pv)
    original_height=height(1:levels)
    open(newunit=stream,file=trim(output_dir)//'/'//members(member)//'.probe.f32', &
      status='new',access='stream',form='unformatted',action='write')
    call observe_cosine(cosine)
    write(stream) dx,dy,ylat0,pi180,physical_dx,physical_dy,cosine,original_height

    ! Reconstruct the routine-owned geometry and state after the cosine experiment.
    call original_geometry
    do c=1,cells
      call write_column_state(gx(c),gy(c))
    enddo

    ! Hypsometric controls: candidate T, q, surface pair, then all, in the original integration.
    do variant=1,4
      t_in=tth(:,:,:,slot); q_in=qvh(:,:,:,slot); t2_in=tt2(:,:,1,slot); td_in=td2(:,:,1,slot)
      do c=1,cells
        if (thermo(1,c)/=ps(gx(c),gy(c),1,slot)) error stop 'surface pressure differs'
        if (variant==1 .or. variant==4) t_in(gx(c),gy(c),2:levels)=thermo(6:4+levels,c)
        if (variant==2 .or. variant==4) q_in(gx(c),gy(c),2:levels)=thermo(6+levels:4+2*levels,c)
        if (variant>=3) then
          t2_in(gx(c),gy(c))=thermo(2,c); td_in(gx(c),gy(c))=thermo(3,c)
        endif
      enddo
      call verttransform_ecmwf_heights(nxmax-1,nymax-1,t2_in,td_in,ps(:,:,1,slot),q_in,t_in, &
        pressure,rho,derivative,z_out,scratch)
      do c=1,cells
        z_thermo(:,c,variant)=z_out(gx(c),gy(c),1:levels)
      enddo
    enddo
    write(stream) z_thermo

    ! s=0 baseline; bits 1/2/4 substitute neighbour heights, centre heights, target;
    ! s=8 uses heights from candidate T/q/surface with the original integration.
    do s=0,8
      do c=1,columns
        call original_geometry
        call substitute(s,centres(c))
        call evaluate(gx(centres(c)),gy(centres(c)),lines)
        write(stream) lines
      enddo
    enddo
    do c=1,columns
      call original_geometry
      call force_winds(centres(c),winds(:,1,c,2),winds(:,2,c,2),forced)
      write(stream) forced
    enddo
    close(stream)
    dxconst=physical_dx; dyconst=physical_dy; height(1:levels)=original_height
  enddo

contains

  subroutine original_geometry
    height(1:levels)=original_height
    dxconst=physical_dx; dyconst=physical_dy
    call verttransform_ecmwf_heights(nxmax-1,nymax-1,tt2(:,:,1,slot),td2(:,:,1,slot), &
      ps(:,:,1,slot),qvh(:,:,:,slot),tth(:,:,:,slot),pressure,rho,derivative, &
      etauvheight(:,:,:,slot),etawheight(:,:,:,slot))
  end subroutine

  subroutine transform(motion)
    real, intent(in) :: motion(0:nxmax-1,0:nymax-1,nwzmax)
    call verttransform_ecmwf_windfields(slot,nxmax-1,nymax-1,u,v,motion,pv,rho,pressure,derivative)
  end subroutine

  ! Unit slope, unit wind and unit spacing make the routine return its own 1/cos(latitude).
  subroutine observe_cosine(value)
    real, intent(out) :: value(2)
    integer :: level
    do level=1,levels
      etauvheight(:,:,level,slot)=real(64*(level-1))
      height(level)=real(64*(level-1))
    enddo
    do level=2,levels
      etauvheight(24,20:21,level,slot)=real(64*(level-1)-1)
      etauvheight(26,20:21,level,slot)=real(64*(level-1)+1)
    enddo
    height(2:levels-1)=height(2:levels-1)-32.
    t_in=u; u=1.; dxconst=1.; dyconst=0.
    call transform(still)
    value=ww(25,20:21,60,slot)
    u=t_in
  end subroutine

  subroutine write_column_state(x,y)
    integer, intent(in) :: x,y
    real :: tv(levels), log_pressure(levels), log_tv(levels), tq(levels,2)
    integer :: level
    tq(:,1)=tth(x,y,1:levels,slot); tq(:,2)=qvh(x,y,1:levels,slot); tq(1,:)=0.
    tv(1)=tt2(x,y,1,slot)*(1.+0.378*ew(td2(x,y,1,slot),ps(x,y,1,slot))/ps(x,y,1,slot))
    log_pressure(1)=0.; log_tv(1)=0.
    do level=2,levels
      tv(level)=tth(x,y,level,slot)*(1.+0.608*qvh(x,y,level,slot))
      log_pressure(level)=log(pressure(x,y,level-1)/pressure(x,y,level))
      log_tv(level)=log(tv(level)/tv(level-1))
    enddo
    write(stream) ps(x,y,1,slot),tt2(x,y,1,slot),td2(x,y,1,slot),tv(1),tq,pressure(x,y,1:levels),tv, &
      etauvheight(x,y,1:levels,slot),log_pressure,log_tv
  end subroutine

  subroutine substitute(scenario,centre)
    integer, intent(in) :: scenario,centre
    integer :: cell
    do cell=1,cells
      if (abs(gx(cell)-gx(centre))+abs(gy(cell)-gy(centre))==1) then
        if (btest(scenario,0)) etauvheight(gx(cell),gy(cell),1:levels,slot)=z(:,cell,2)
        if (scenario==8) etauvheight(gx(cell),gy(cell),1:levels,slot)=z_thermo(:,cell,4)
      endif
    enddo
    if (btest(scenario,1)) etauvheight(gx(centre),gy(centre),1:levels,slot)=z(:,centre,2)
    if (scenario==8) etauvheight(gx(centre),gy(centre),1:levels,slot)=z_thermo(:,centre,4)
    if (btest(scenario,2)) height(1:levels)=target(:,2)
  end subroutine

  ! U, V, zero/X/Y/full W, then the direct X and Y terms (zero native motion, no subtraction).
  subroutine evaluate(x,y,result)
    integer, intent(in) :: x,y
    real, intent(out) :: result(levels,8)
    integer :: control
    do control=0,3
      dxconst=merge(physical_dx,0.,btest(control,0)); dyconst=merge(physical_dy,0.,btest(control,1))
      call transform(w)
      result(:,3+control)=ww(x,y,1:levels,slot)
    enddo
    result(:,1)=uu(x,y,1:levels,slot); result(:,2)=vv(x,y,1:levels,slot)
    dxconst=physical_dx; dyconst=0.
    call transform(still)
    result(:,7)=ww(x,y,1:levels,slot)
    dxconst=0.; dyconst=physical_dy
    call transform(still)
    result(:,8)=ww(x,y,1:levels,slot)
    dxconst=physical_dx; dyconst=physical_dy
  end subroutine

  ! Present a requested prepared wind by equal native values at both bracket ends. A slot counts
  ! only when the routine's own remapped wind equals the request bit for bit.
  subroutine force_winds(centre,want_u,want_v,result)
    integer, intent(in) :: centre
    real, intent(in) :: want_u(levels),want_v(levels)
    real, intent(out) :: result(levels,6)
    real :: keep_u(levels),keep_v(levels)
    integer :: x,y,level,upper,phase,attempt,n
    x=gx(centre); y=gy(centre)
    keep_u=u(x,y,1:levels); keep_v=v(x,y,1:levels)
    result=0.
    do attempt=1,size(offsets)
      do phase=0,2
        upper=2
        do level=2,levels-1
          do while (upper<levels .and. etauvheight(x,y,upper,slot)<height(level))
            upper=upper+1
          enddo
          if (mod(level,3)==phase) then
            u(x,y,upper-1:upper)=want_u(level); v(x,y,upper-1:upper)=want_v(level)
            do n=1,abs(offsets(attempt))
              u(x,y,upper-1:upper)=nearest(u(x,y,upper),real(offsets(attempt)))
              v(x,y,upper-1:upper)=nearest(v(x,y,upper),real(offsets(attempt)))
            enddo
          endif
        enddo
        dxconst=physical_dx; dyconst=0.
        call transform(still)
        do level=2,levels-1
          if (result(level,5)==0. .and. uu(x,y,level,slot)==want_u(level)) then
            result(level,1)=uu(x,y,level,slot); result(level,3)=ww(x,y,level,slot); result(level,5)=1.
          endif
        enddo
        dxconst=0.; dyconst=physical_dy
        call transform(still)
        do level=2,levels-1
          if (result(level,6)==0. .and. vv(x,y,level,slot)==want_v(level)) then
            result(level,2)=vv(x,y,level,slot); result(level,4)=ww(x,y,level,slot); result(level,6)=1.
          endif
        enddo
      enddo
    enddo
    u(x,y,1:levels)=keep_u; v(x,y,1:levels)=keep_v
    dxconst=physical_dx; dyconst=physical_dy
  end subroutine
end program
